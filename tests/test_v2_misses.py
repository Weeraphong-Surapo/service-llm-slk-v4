import pytest
from fastapi.testclient import TestClient

from app import v2_misses as M


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.delenv('ENTREPRENEUR_API_KEY', raising=False)


def test_record_merges_repeats_marks_persons_and_resolves():
    M.record('0105540019953', 'บริษัท เจพี ดี วิชั่น จำกัด', 'not_found', source='OCR 2.1.1', user='u1')
    M.record('0105540019953', 'บริษัท เจพี ดี วิชั่น จำกัด', 'not_found', source='OCR 2.1.1')
    M.record(None, 'นายสมชาย ใจดี', 'not_found')
    M.record(None, 'บริษัท ทวิน จำกัด', 'many', 'ชื่อตรงกันหลายราย')
    M.record(None, None, 'not_found')                       # nothing to keep
    M.record('0105540019953', None, 'invalid')              # not a kept status
    got = M.listing()
    assert got['total'] == 3
    jp = next(i for i in got['items'] if i['tax_id'] == '0105540019953')
    assert jp['seen'] == 2 and jp['user'] == 'u1' and not jp['person']
    assert M.listing(person=True)['items'][0]['name'] == 'นายสมชาย ใจดี'
    assert M.listing(status='many')['total'] == 1 and M.listing(q='เจพี')['total'] == 1
    M.resolve(tax_id='0105540019953'); M.resolve(name='บริษัท ทวิน จำกัด')
    assert M.listing()['total'] == 1 and M.listing(resolved=True)['total'] == 3


def test_ocr_lookup_misses_are_recorded(monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, '_fetch', lambda t: None)                      # the API has no such ID (404)
    monkeypatch.setattr(E, 'search', lambda n: [])
    schema = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {
        k: {'type': ['string', 'null']} for k in ('Code', 'Name1', 'TaxNo', 'Address', 'PersonType')}}}}
    E.MISS_CONTEXT.set(('OCR 2.1.1 รายละเอียดลูกหนี้', 'abc'))
    E.enrich_records({'document': {'Code': None, 'Name1': 'บริษัท เจพี ดี วิชั่น จำกัด', 'TaxNo': '0105540019953'}}, schema, '', [])
    E.enrich_records({'document': {'Code': None, 'Name1': 'บริษัท ไม่มีในฐาน จำกัด', 'TaxNo': None}}, schema, '', [])
    items = {i['tax_id'] or i['name']: i for i in M.listing()['items']}
    assert items['0105540019953']['source'] == 'OCR 2.1.1 รายละเอียดลูกหนี้' and items['0105540019953']['user'] == 'abc'
    assert items['บริษัท ไม่มีในฐาน จำกัด']['status'] == 'not_found'


def test_api_unreachable_records_nothing(monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    def boom(t): raise TimeoutError()
    monkeypatch.setattr(E, '_fetch', boom)
    schema = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {
        k: {'type': ['string', 'null']} for k in ('Code', 'Name1', 'TaxNo')}}}}
    E.enrich_records({'document': {'Code': None, 'Name1': 'บริษัท ก จำกัด', 'TaxNo': '0105540019953'}}, schema, '', [])
    assert M.listing()['total'] == 0


def test_admin_endpoints(monkeypatch):
    from app.invoice_v2 import app
    monkeypatch.setenv('V2_ADMIN_KEYS', 'adm')
    c = TestClient(app)
    rows = [{'tax_id': '0105540019953', 'name': 'บริษัท ก จำกัด', 'status': 'not_found'},
            {'tax_id': '', 'name': 'บริษัท ข จำกัด', 'status': 'many', 'note': 'x'},
            {'tax_id': '12345', 'name': '', 'status': 'invalid'}]
    assert c.post('/api/v2/admin/entrepreneur-misses', json={'rows': rows, 'source': 'web Excel', 'user': 'admin@a'}).status_code == 401
    r = c.post('/api/v2/admin/entrepreneur-misses', json={'rows': rows, 'source': 'web Excel', 'user': 'admin@a'}, headers={'X-API-Key': 'adm'})
    assert r.json() == {'recorded': 2}
    got = c.get('/api/v2/admin/entrepreneur-misses', headers={'X-API-Key': 'adm'}).json()
    assert got['total'] == 2 and got['items'][0]['source'] == 'web Excel'
    c.post('/api/v2/admin/entrepreneur-misses', json={'rows': [{'tax_id': '0105540019953', 'status': 'found'}]}, headers={'X-API-Key': 'adm'})
    assert c.get('/api/v2/admin/entrepreneur-misses', headers={'X-API-Key': 'adm'}).json()['total'] == 1


def test_name_search_misses_keep_the_job_source(monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, 'search', lambda n: [])
    schema = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {'records': {'type': 'array', 'items': {
        'type': 'object', 'properties': {k: {'type': ['string', 'null']} for k in ('Code', 'Name1', 'TaxNo')}}}}}}}
    E.MISS_CONTEXT.set(('OCR 1.1.1', 'abc'))
    recs = [{'Code': str(i), 'Name1': f'สมาคมทดสอบ {i}', 'TaxNo': None} for i in range(6)]
    E.enrich_records({'document': {'records': recs}}, schema, '', [])
    items = M.listing()['items']
    assert len(items) == 6 and {i['source'] for i in items} == {'OCR 1.1.1'}
    M.record(None, 'สมาคมทดสอบ 0', 'not_found')            # a repeat without a source keeps the known one
    assert next(i for i in M.listing()['items'] if i['name'] == 'สมาคมทดสอบ 0')['source'] == 'OCR 1.1.1'
