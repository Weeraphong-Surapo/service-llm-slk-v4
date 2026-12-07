import io, time
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from app import invoice_v2 as v
from app.v2_history import analyze, sum_check

KEY={'X-API-Key':'test-key-a'}
ADMIN={'X-API-Key':'admin-1'}
SHAPED='Read. Requested JSON structure: {"items":[{"amount":number|null}],"summary":{"total_amount":number|null}}'


def _png():
    b=io.BytesIO();Image.new('RGB',(48,48)).save(b,format='PNG');return b.getvalue()


def _wait(c,url,want=('completed','failed','cancelled')):
    for _ in range(300):
        s=c.get(url,headers=KEY).json()
        if s['status'] in want:return s
        time.sleep(.02)
    raise AssertionError(s)


def _client(tmp_path,monkeypatch,process):
    monkeypatch.setenv('V2_QUEUE_DB',str(tmp_path/'q.db'))
    monkeypatch.setenv('V2_ADMIN_KEYS','admin-1')
    monkeypatch.setenv('V2_VERSION','test-ver')
    monkeypatch.setattr(v,'run_extract',process)
    return TestClient(v.app)


def test_completed_failed_rejected_and_daily_summary(tmp_path,monkeypatch):
    def process(raw,params):
        if params['prompt'].startswith('boom'):raise HTTPException(502,{'error':'all_pages_failed','pages':[{'page':1,'reason':'v2_incomplete_model_output'}]})
        return [{'items':[{'amount':10.0},{'amount':5.5}],'summary':{'total_amount':15.5}},
                {'items':[{'amount':1.0},{'amount':None}],'summary':{'total_amount':9.0}}]
    with _client(tmp_path,monkeypatch,process) as c:
        ok=c.post('/api/v2/extract',headers=KEY,files={'file':('inv-01.png',_png(),'image/png')},data={'prompt':SHAPED,'speed':'fast'}).json()
        bad=c.post('/api/v2/extract',headers=KEY,files={'file':('scan.png',_png(),'image/png')},data={'prompt':'boom please'}).json()
        _wait(c,ok['status_url']);_wait(c,bad['status_url'])
        assert c.post('/api/v2/extract',headers=KEY,files={'file':('notes.txt',b'hello','text/plain')},data={'prompt':'read'}).status_code==422
        assert c.post('/api/v2/extract',headers=KEY,files={'file':('x.png',_png())},data={'prompt':'Requested JSON structure: {"a":nu ll}'}).status_code==422

        r=c.get('/api/v2/admin/history/'+ok['job_id'],headers=ADMIN).json()
        assert r['status']=='completed' and r['file_name']=='inv-01.png' and r['file_type']=='png' and r['file_bytes']>0
        assert r['page_count']==1 and r['speed']=='fast' and r['prompt']==SHAPED and r['prompt_mode']=='structured'
        assert r['pages_returned']==2 and r['sum_checks']==2 and r['sum_checks_ok']==1 and r['null_values']==1
        assert r['version']=='test-ver' and r['queue_wait_s'] is not None and r['processing_s'] is not None

        f=c.get('/api/v2/admin/history/'+bad['job_id'],headers=ADMIN).json()
        assert f['status']=='failed' and f['error_code']=='all_pages_failed' and f['prompt_mode']=='plain'
        assert f['error_detail']['detail']['pages'][0]['reason']=='v2_incomplete_model_output'

        rej=c.get('/api/v2/admin/history',headers=ADMIN,params={'status':'rejected'}).json()
        codes={x['error_code']:x for x in rej['items']}
        assert set(codes)=={'invalid_document','invalid_requested_structure'}
        assert codes['invalid_document']['file_name']=='notes.txt' and codes['invalid_document']['file_bytes']==5
        assert codes['invalid_requested_structure']['prompt_mode']=='invalid'

        listing=c.get('/api/v2/admin/history',headers=ADMIN).json()
        assert listing['total']==4 and listing['items'][0]['submitted_at']>=listing['items'][-1]['submitted_at']

        day=c.get('/api/v2/admin/summary/daily',headers=ADMIN).json()
        assert day['timezone']=='Asia/Bangkok' and len(day['days'])==1
        d=day['days'][0]
        assert d['jobs']==4 and d['completed']==1 and d['failed']==1 and d['rejected']==2 and d['error_rate']==0.5
        assert d['sum_checks']==2 and d['sum_checks_ok']==1 and d['sum_check_pass_rate']==0.5
        assert d['avg_seconds_per_page'] is not None
        assert c.get('/api/v2/admin/summary/daily',headers=ADMIN,params={'date_from':'2000-01-01','date_to':'2000-01-02'}).json()['days']==[]


def test_cancelled_job_is_recorded(tmp_path,monkeypatch):
    import threading
    release=threading.Event();entered=threading.Event()
    def process(raw,params):entered.set();release.wait(5);return {}
    with _client(tmp_path,monkeypatch,process) as c:
        a=c.post('/api/v2/extract',headers=KEY,files={'file':('a.png',_png())},data={'prompt':'read'}).json()
        assert entered.wait(3)
        b=c.post('/api/v2/extract',headers=KEY,files={'file':('b.png',_png())},data={'prompt':'read'}).json()
        assert c.post(b['status_url']+'/cancel',headers=KEY).json()['status']=='cancelled'
        release.set();_wait(c,a['status_url'])
        assert c.get('/api/v2/admin/history/'+b['job_id'],headers=ADMIN).json()['status']=='cancelled'


def test_admin_endpoints_require_admin_key(tmp_path,monkeypatch):
    with _client(tmp_path,monkeypatch,lambda raw,params:{}) as c:
        assert c.get('/api/v2/admin/history').status_code==401
        assert c.get('/api/v2/admin/history',headers=KEY).status_code==401      # client key is not an admin key
        assert c.get('/api/v2/admin/history',headers=ADMIN).status_code==200
        monkeypatch.setenv('V2_ADMIN_KEYS','')
        assert c.get('/api/v2/admin/summary/daily',headers=ADMIN).status_code==503


def test_history_failure_never_breaks_ocr(tmp_path,monkeypatch):
    with _client(tmp_path,monkeypatch,lambda raw,params:{'ok':True}) as c:
        def broken(*a,**k):raise RuntimeError('disk full')
        h=v.app.state.history
        monkeypatch.setattr(h,'db',broken)
        j=c.post('/api/v2/extract',headers=KEY,files={'file':('a.png',_png())},data={'prompt':'read'}).json()
        assert _wait(c,j['status_url'])['result']=={'ok':True}


def test_analyze_and_sum_check():
    assert sum_check({'items':[{'amount':1},{'amount':2}],'total_amount':3}) is True
    assert sum_check({'items':[{'amount':1}],'summary':{'total_amount':3}}) is False
    assert sum_check({'items':[],'total_amount':3}) is None and sum_check({'items':[{'amount':1}]}) is None
    custom={'mode':'custom','documents':[{'fields':[{'name':'a','value':None},{'name':'b','value':'x'}],'warnings':['a:unconfirmed']},
                                         {'fields':[],'warnings':['page_extraction_failed','v2_x']}]}
    assert analyze(custom)=={'pages_returned':2,'failed_pages':1,'warnings_count':3,'null_values':1,'sum_checks':0,'sum_checks_ok':0}
    env={'result':{'items':[{'amount':2}],'total_amount':2,'x':None},'description_audit':[]}
    assert analyze(env)['sum_checks_ok']==1 and analyze(env)['null_values']==1
