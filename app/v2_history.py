"""Permanent per-job OCR history (metadata, prompt, errors, accuracy checks). Never stores document bytes or results.

Writes are best effort: a history failure is logged and never fails an OCR job.
"""
import io
import json
import logging
import math
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

LOG = logging.getLogger(__name__)
TZ_OFFSET = '+7 hours'  # daily summaries use Asia/Bangkok calendar days

COLUMNS = '''job_id TEXT PRIMARY KEY, client TEXT, submitted_at REAL NOT NULL, started_at REAL, finished_at REAL,
  status TEXT NOT NULL, attempts INTEGER DEFAULT 0, error_code TEXT, error_detail TEXT,
  file_name TEXT, file_type TEXT, file_bytes INTEGER, page_count INTEGER, has_text_layer INTEGER,
  speed TEXT, include_evidence INTEGER, prompt_mode TEXT, prompt_chars INTEGER, prompt TEXT,
  pages_returned INTEGER, failed_pages INTEGER, warnings_count INTEGER, null_values INTEGER,
  sum_checks INTEGER, sum_checks_ok INTEGER, version TEXT, model TEXT'''
# Pipeline metrics (counts and seconds only). Added to existing databases on start.
METRIC_COLUMNS = {'pipeline': 'TEXT', 'ocr_engine': 'TEXT', 'ocr_blocks': 'INTEGER', 'vlm_calls': 'INTEGER',
                  'page_fallbacks': 'INTEGER', 'corrections': 'INTEGER', 'review_fields': 'INTEGER',
                  'ocr_seconds': 'REAL', 'layout_seconds': 'REAL', 'mapping_seconds': 'REAL',
                  'validation_seconds': 'REAL', 'vlm_seconds': 'REAL', 'total_seconds': 'REAL'}


def describe(raw):
    """File type, page count and whether a PDF carries a real text layer."""
    if raw.startswith(b'%PDF-'):
        try:
            import pymupdf
            with pymupdf.open(stream=raw, filetype='pdf') as doc:
                pages = len(doc)
                text = any(doc[i].get_text().strip() for i in range(min(pages, 3))) if not doc.needs_pass else None
                return 'pdf', pages, None if text is None else int(text)
        except Exception:
            return 'pdf', None, None
    if raw.startswith(b'\x89PNG'):
        return 'png', 1, 0
    if raw.startswith(b'\xff\xd8\xff'):
        return 'jpeg', 1, 0
    return 'unknown', None, None


def _num(v):
    return type(v) in (int, float) and math.isfinite(v)


def _nulls(v):
    if v is None:
        return 1
    if isinstance(v, dict):
        return sum(_nulls(x) for x in v.values())
    if isinstance(v, list):
        return sum(_nulls(x) for x in v)
    return 0


def _total(page):
    for holder in (page.get('summary'), page):
        if isinstance(holder, dict):
            for key in ('total_amount', 'subtotal', 'subtotal_net', 'total_before_vat'):
                if _num(holder.get(key)):
                    return holder[key]
    return None


def sum_check(page):
    """None when not checkable; else True if items' amounts add up to the pre-VAT total (±0.01)."""
    items = page.get('items') if isinstance(page, dict) else None
    total = _total(page) if isinstance(page, dict) else None
    if not isinstance(items, list) or not items or total is None:
        return None
    amounts = [i.get('amount') for i in items if isinstance(i, dict)]
    if not amounts or any(a is not None and not _num(a) for a in amounts):
        return None
    return abs(sum(a or 0 for a in amounts) - total) < 0.011


def analyze(result):
    """Counts taken from a completed job result (custom fields or a shaped JSON)."""
    out = dict(pages_returned=None, failed_pages=0, warnings_count=0, null_values=0, sum_checks=0, sum_checks_ok=0)
    if isinstance(result, dict) and result.get('mode') == 'custom':
        docs = result.get('documents') or []
        out['pages_returned'] = len(docs)
        for d in docs:
            w = d.get('warnings') or []
            out['warnings_count'] += len(w)
            out['failed_pages'] += 'page_extraction_failed' in w
            out['null_values'] += sum(1 for f in d.get('fields') or [] if f.get('value') is None)
        return out
    if isinstance(result, dict) and result.get('mode') in ('text', 'raw_text'):
        pages = result.get('pages') or []
        out['pages_returned'] = len(pages)
        out['warnings_count'] = sum(len(p.get('warnings') or []) for p in pages)
        out['failed_pages'] = sum(1 for p in pages if not p.get('text'))
        return out
    if isinstance(result, dict) and 'result' in result and 'description_audit' in result:
        result = result['result']
    pages = result if isinstance(result, list) else [result]
    out['pages_returned'] = len(pages)
    out['null_values'] = _nulls(pages)
    for p in pages:
        ok = sum_check(p)
        if ok is not None:
            out['sum_checks'] += 1
            out['sum_checks_ok'] += ok
    return out


class History:
    def __init__(self, path, version=None, model=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.version, self.model = version, model
        self.lock = threading.Lock()
        with self.db() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute(f'CREATE TABLE IF NOT EXISTS job_log({COLUMNS})')
            c.execute('CREATE INDEX IF NOT EXISTS job_log_submitted ON job_log(submitted_at)')
            c.execute('CREATE INDEX IF NOT EXISTS job_log_status ON job_log(status)')
            have = {r[1] for r in c.execute('PRAGMA table_info(job_log)')}
            for name, kind in METRIC_COLUMNS.items():
                if name not in have:
                    c.execute(f'ALTER TABLE job_log ADD COLUMN {name} {kind}')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as c:
            c.row_factory = sqlite3.Row
            with c:
                yield c

    def _safe(self, sql, args):
        try:
            with self.lock, self.db() as c:
                c.execute(sql, args)
        except Exception:
            LOG.exception('History write failed')

    @staticmethod
    def _mode(prompt):
        from .v2_output_shape import requested_shape
        try:
            return 'structured' if requested_shape(prompt) else 'plain'
        except ValueError:
            return 'invalid'

    def submitted(self, job, client, raw, params, file_name):
        prompt = (params or {}).get('prompt') or ''
        mode = (params or {}).get('mode')
        mode = mode + ':' + params.get('text_engine', 'ocr') if mode in ('text', 'raw_text') else self._mode(prompt)
        ftype, pages, text = describe(raw)
        self._safe('''INSERT OR REPLACE INTO job_log(job_id,client,submitted_at,status,file_name,file_type,file_bytes,
            page_count,has_text_layer,speed,include_evidence,prompt_mode,prompt_chars,prompt,version,model)
            VALUES(?,?,?,'queued',?,?,?,?,?,?,?,?,?,?,?,?)''',
                   (job, client[:12], time.time(), file_name, ftype, len(raw), pages, text, params.get('speed'),
                    int(bool(params.get('include_evidence'))), mode, len(prompt), prompt, self.version, self.model))

    def rejected(self, client, file_name, raw, size, params, status_code, detail):
        """An upload refused before queueing (bad file, too large, bad structure, queue full)."""
        import uuid
        prompt = (params or {}).get('prompt') or ''
        ftype, pages, text = describe(raw) if raw else (None, None, None)
        self._safe('''INSERT INTO job_log(job_id,client,submitted_at,finished_at,status,error_code,error_detail,file_name,
            file_type,file_bytes,page_count,has_text_layer,speed,include_evidence,prompt_mode,prompt_chars,prompt,version,model)
            VALUES(?,?,?,?,'rejected',?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                   ('rej_' + uuid.uuid4().hex[:28], (client or '')[:12], time.time(), time.time(),
                    detail if isinstance(detail, str) else 'validation_error',
                    json.dumps({'status_code': status_code, 'detail': detail}, ensure_ascii=False, default=str),
                    file_name, ftype, len(raw) if raw else size, pages, text, (params or {}).get('speed'),
                    int(bool((params or {}).get('include_evidence'))), self._mode(prompt) if prompt else None,
                    len(prompt), prompt, self.version, self.model))

    def started(self, job):
        self._safe("UPDATE job_log SET status='running',started_at=?,attempts=attempts+1 WHERE job_id=?", (time.time(), job))

    def finished(self, job, state, result_json=None, error_json=None):
        code = detail = None
        if error_json:
            try:
                err = json.loads(error_json)
            except ValueError:
                err = error_json
            d = err.get('detail', err) if isinstance(err, dict) else err
            code = d.get('error') or d.get('reason') if isinstance(d, dict) else str(d)
            detail = json.dumps(err, ensure_ascii=False)
        stats = {}
        if result_json:
            try:
                stats = analyze(json.loads(result_json))
            except Exception:
                LOG.exception('History analysis failed')
        cols = ['status=?', 'finished_at=?', 'error_code=?', 'error_detail=?'] + [f'{k}=?' for k in stats]
        self._safe(f"UPDATE job_log SET {','.join(cols)} WHERE job_id=?",
                   (state, time.time(), code, detail, *stats.values(), job))

    def metrics(self, job, values):
        values = {k: v for k, v in (values or {}).items() if k in METRIC_COLUMNS}
        if values:
            self._safe(f"UPDATE job_log SET {','.join(k + '=?' for k in values)} WHERE job_id=?", (*values.values(), job))

    # ---- queries -------------------------------------------------------
    @staticmethod
    def _row(r):
        d = dict(r)
        for k in ('submitted_at', 'started_at', 'finished_at'):
            d[k + '_iso'] = time.strftime('%Y-%m-%dT%H:%M:%S+07:00', time.gmtime(d[k] + 7 * 3600)) if d[k] else None
        d['queue_wait_s'] = round(d['started_at'] - d['submitted_at'], 2) if d['started_at'] else None
        d['processing_s'] = round(d['finished_at'] - d['started_at'], 2) if d['finished_at'] and d['started_at'] else None
        d['has_text_layer'] = None if d['has_text_layer'] is None else bool(d['has_text_layer'])
        d['include_evidence'] = bool(d['include_evidence'])
        if d['error_detail']:
            try:
                d['error_detail'] = json.loads(d['error_detail'])
            except ValueError:
                pass
        return d

    def list(self, date_from=None, date_to=None, status=None, limit=100, offset=0):
        where, args = [], []
        if date_from:
            where.append(f"date(submitted_at,'unixepoch','{TZ_OFFSET}')>=?"); args.append(date_from)
        if date_to:
            where.append(f"date(submitted_at,'unixepoch','{TZ_OFFSET}')<=?"); args.append(date_to)
        if status:
            where.append('status=?'); args.append(status)
        sql = ' WHERE ' + ' AND '.join(where) if where else ''
        with self.db() as c:
            total = c.execute('SELECT count(*) FROM job_log' + sql, args).fetchone()[0]
            rows = c.execute('SELECT * FROM job_log' + sql + ' ORDER BY submitted_at DESC LIMIT ? OFFSET ?',
                             (*args, limit, offset)).fetchall()
        return {'total': total, 'limit': limit, 'offset': offset, 'items': [self._row(r) for r in rows]}

    def get(self, job):
        with self.db() as c:
            r = c.execute('SELECT * FROM job_log WHERE job_id=?', (job,)).fetchone()
        return self._row(r) if r else None

    def daily(self, date_from=None, date_to=None):
        where, args = [], []
        day = f"date(submitted_at,'unixepoch','{TZ_OFFSET}')"
        if date_from:
            where.append(f'{day}>=?'); args.append(date_from)
        if date_to:
            where.append(f'{day}<=?'); args.append(date_to)
        sql = f'''SELECT {day} AS day, count(*) AS jobs, coalesce(sum(page_count),0) AS pages,
            sum(status='completed') AS completed, sum(status='failed') AS failed, sum(status='cancelled') AS cancelled,
            sum(status='rejected') AS rejected,
            sum(status IN ('queued','running','cancelling')) AS in_progress,
            sum(CASE WHEN status='completed' THEN finished_at-started_at END) AS proc_s,
            sum(CASE WHEN status='completed' THEN page_count END) AS proc_pages,
            avg(CASE WHEN started_at IS NOT NULL THEN started_at-submitted_at END) AS avg_wait,
            coalesce(sum(sum_checks),0) AS checks, coalesce(sum(sum_checks_ok),0) AS checks_ok,
            coalesce(sum(failed_pages),0) AS failed_pages
            FROM job_log {' WHERE ' + ' AND '.join(where) if where else ''} GROUP BY day ORDER BY day DESC'''
        with self.db() as c:
            rows = c.execute(sql, args).fetchall()
        out = []
        for r in rows:
            done = (r['completed'] or 0) + (r['failed'] or 0)
            out.append({
                'date': r['day'], 'jobs': r['jobs'], 'pages': r['pages'],
                'completed': r['completed'] or 0, 'failed': r['failed'] or 0, 'cancelled': r['cancelled'] or 0,
                'rejected': r['rejected'] or 0,
                'in_progress': r['in_progress'] or 0, 'failed_pages': r['failed_pages'],
                'error_rate': round((r['failed'] or 0) / done, 4) if done else None,
                'avg_seconds_per_page': round(r['proc_s'] / r['proc_pages'], 2) if r['proc_s'] and r['proc_pages'] else None,
                'avg_queue_wait_s': round(r['avg_wait'], 2) if r['avg_wait'] is not None else None,
                'sum_checks': r['checks'], 'sum_checks_ok': r['checks_ok'],
                'sum_check_pass_rate': round(r['checks_ok'] / r['checks'], 4) if r['checks'] else None,
            })
        return {'timezone': 'Asia/Bangkok', 'days': out}
