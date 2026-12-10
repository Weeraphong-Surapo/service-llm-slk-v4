"""Keeps every uploaded document, one folder per day (Asia/Bangkok), so problem documents can be re-tested.

Layout under V2_UPLOAD_DIR (default: <queue dir>/uploads):

    2026-12-10/
        <job_id>.pdf      the file exactly as uploaded
        <job_id>.json     original file name, client id, prompt, options, then status, error and result

Writes are best effort: a storage failure is logged and never fails an OCR job. Files are readable by
the service user only. V2_UPLOAD_RETENTION_DAYS > 0 deletes day folders older than that (default 0 =
keep forever).
"""
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path

LOG = logging.getLogger(__name__)
BANGKOK = 7 * 3600
JOB_ID = re.compile(r'^[0-9a-f]{32}$')
DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def day_of(ts):
    return time.strftime('%Y-%m-%d', time.gmtime(ts + BANGKOK))


def extension(raw):
    if raw.startswith(b'%PDF-'):
        return '.pdf'
    if raw.startswith(b'\x89PNG'):
        return '.png'
    if raw.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    return '.bin'


class Uploads:
    def __init__(self, root, retention_days=0):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.retention_days = retention_days
        self.lock = threading.Lock()
        self._swept = 0.0

    def _meta_path(self, job):
        for d in sorted(self.root.iterdir(), reverse=True):
            p = d / f'{job}.json'
            if p.exists():
                return p
        return None

    def _write_json(self, path, data):
        tmp = path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(path)

    # ---- queue hooks ------------------------------------------------------------
    def submitted(self, job, client, raw, params, file_name):
        try:
            now = time.time()
            folder = self.root / day_of(now)
            folder.mkdir(exist_ok=True, mode=0o700)
            path = folder / f'{job}{extension(raw)}'
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(raw)
            with self.lock:
                self._write_json(folder / f'{job}.json', {
                    'job_id': job, 'file': path.name, 'original_file_name': file_name, 'bytes': len(raw),
                    'client': (client or '')[:12], 'submitted_at': time.strftime('%Y-%m-%dT%H:%M:%S+07:00', time.gmtime(now + BANGKOK)),
                    'prompt': (params or {}).get('prompt'), 'include_evidence': bool((params or {}).get('include_evidence')),
                    'speed': (params or {}).get('speed'), 'version': os.getenv('V2_VERSION'), 'status': 'queued'})
            self._sweep(now)
        except Exception:
            LOG.exception('Upload storage failed')

    def finished(self, job, state, result_json=None, error_json=None):
        try:
            with self.lock:
                p = self._meta_path(job)
                if p is None:
                    return
                meta = json.loads(p.read_text())
                meta['status'] = state
                meta['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%S+07:00', time.gmtime(time.time() + BANGKOK))
                meta['error'] = json.loads(error_json) if error_json else None
                meta['result'] = json.loads(result_json) if result_json else None
                self._write_json(p, meta)
        except Exception:
            LOG.exception('Upload metadata update failed')

    def _sweep(self, now):
        if self.retention_days <= 0 or now - self._swept < 3600:
            return
        self._swept = now
        cutoff = day_of(now - self.retention_days * 86400)
        for d in self.root.iterdir():
            if d.is_dir() and DAY.match(d.name) and d.name < cutoff:
                shutil.rmtree(d, ignore_errors=True)

    # ---- admin queries ----------------------------------------------------------
    def days(self):
        out = []
        for d in sorted((d for d in self.root.iterdir() if d.is_dir() and DAY.match(d.name)), reverse=True):
            files = [f for f in d.iterdir() if f.suffix != '.json' and not f.name.endswith('.tmp')]
            out.append({'date': d.name, 'files': len(files), 'bytes': sum(f.stat().st_size for f in files)})
        return out

    def list(self, day, status=None):
        if not DAY.match(day or ''):
            raise ValueError('invalid_date')
        folder = self.root / day
        items = []
        if folder.is_dir():
            for p in sorted(folder.glob('*.json')):
                try:
                    m = json.loads(p.read_text())
                except ValueError:
                    continue
                if status and m.get('status') != status:
                    continue
                items.append({k: m.get(k) for k in ('job_id', 'file', 'original_file_name', 'bytes', 'client', 'submitted_at',
                                                    'finished_at', 'status', 'error', 'version')})
        items.sort(key=lambda m: m.get('submitted_at') or '')
        return {'date': day, 'total': len(items), 'items': items}

    def meta(self, job):
        if not JOB_ID.match(job or ''):
            return None
        p = self._meta_path(job)
        return json.loads(p.read_text()) if p else None

    def file(self, job):
        m = self.meta(job)
        if not m:
            return None, None
        p = self._meta_path(job).with_name(m['file'])
        return (p, m) if p.exists() else (None, None)
