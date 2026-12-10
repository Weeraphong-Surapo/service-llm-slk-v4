import json
import os
import time

from fastapi.testclient import TestClient

from app import invoice_v2 as v
from app.v2_uploads import Uploads, day_of

PDF = b'%PDF-1.4 fake'


def test_store_by_day_with_metadata_and_result(tmp_path):
    u = Uploads(tmp_path)
    job = 'a' * 32
    u.submitted(job, 'c' * 64, PDF, {'prompt': 'อ่านใบกำกับ', 'speed': 'fast'}, '../../ใบกำกับ 01.pdf')
    day = tmp_path / day_of(time.time())
    assert (day / f'{job}.pdf').read_bytes() == PDF
    assert oct(os.stat(day / f'{job}.pdf').st_mode & 0o777) == '0o600'
    m = json.loads((day / f'{job}.json').read_text())
    assert m['original_file_name'] == '../../ใบกำกับ 01.pdf' and m['prompt'] == 'อ่านใบกำกับ' and m['status'] == 'queued' and m['client'] == 'c' * 12
    u.finished(job, 'completed', json.dumps({'document_number': 'IV1'}), None)
    m = u.meta(job)
    assert m['status'] == 'completed' and m['result'] == {'document_number': 'IV1'} and m['error'] is None
    listing = u.list(day.name)
    assert listing['total'] == 1 and listing['items'][0]['job_id'] == job and 'result' not in listing['items'][0]
    assert u.days()[0] == {'date': day.name, 'files': 1, 'bytes': len(PDF)}
    assert u.file(job)[0] == day / f'{job}.pdf'
    assert u.meta('../etc') is None and u.file('x')[0] is None


def test_retention_removes_old_day_folders(tmp_path):
    (tmp_path / '2020-01-01').mkdir()
    u = Uploads(tmp_path, retention_days=30)
    u.submitted('b' * 32, 'c', PDF, {}, 'x.pdf')
    assert not (tmp_path / '2020-01-01').exists() and u.days()[0]['files'] == 1


def test_queue_stores_upload_and_admin_can_download(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_QUEUE_DB', str(tmp_path / 'q' / 'jobs.sqlite'))
    monkeypatch.setenv('V2_API_KEYS', 'k1'); monkeypatch.setenv('V2_ADMIN_KEYS', 'adm')
    monkeypatch.setattr(v, 'run_extract', lambda raw, params: {'document_number': 'IV9'})
    with TestClient(v.app) as c:
        r = c.post('/api/v2/extract', headers={'X-API-Key': 'k1'}, files={'file': ('bill.pdf', PDF, 'application/pdf')},
                   data={'prompt': 'read', 'speed': 'fast'})
        job = r.json()['job_id']
        for _ in range(100):
            if c.get(f'/api/v2/extract/{job}', headers={'X-API-Key': 'k1'}).json()['status'] == 'completed':
                break
            time.sleep(0.05)
        assert c.get('/api/v2/admin/files', headers={'X-API-Key': 'k1'}).status_code == 401
        days = c.get('/api/v2/admin/files', headers={'X-API-Key': 'adm'}).json()['days']
        assert days[0]['files'] == 1
        day = c.get('/api/v2/admin/files', params={'date': days[0]['date']}, headers={'X-API-Key': 'adm'}).json()
        assert day['items'][0]['job_id'] == job and day['items'][0]['original_file_name'] == 'bill.pdf'
        f = c.get(f'/api/v2/admin/files/{job}', headers={'X-API-Key': 'adm'})
        assert f.status_code == 200 and f.content == PDF and 'bill.pdf' in f.headers['content-disposition']
        meta = c.get(f'/api/v2/admin/files/{job}/meta', headers={'X-API-Key': 'adm'}).json()
        assert meta['status'] == 'completed' and meta['result'] == {'document_number': 'IV9'} and meta['prompt'] == 'read'
        assert c.get('/api/v2/admin/files/' + 'f' * 32, headers={'X-API-Key': 'adm'}).status_code == 404
    assert (tmp_path / 'q' / 'uploads').is_dir()
