import io, threading, time
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from PIL import Image
from app import invoice_v2 as v

KEY={'X-API-Key':'test-key-a'}


def test_100_simultaneous_jobs_then_overflow(tmp_path,monkeypatch):
    monkeypatch.setenv('V2_QUEUE_DB',str(tmp_path/'queue.db'))
    done=threading.Event(); entered=threading.Event();active=[]
    def process(raw,params):
        assert params=={'prompt':'read','include_evidence':False,'speed':'thorough'}
        active.append(1); assert len(active)==1; entered.set();done.wait(30);active.pop()
        return v.CustomResult(documents=[],page_count=0,processing_time=v.Timing(minutes=0,seconds=0,total_seconds=0))
    monkeypatch.setattr(v,'run_extract',process)
    b=io.BytesIO();Image.new('RGB',(48,48)).save(b,format='PNG');img=b.getvalue()
    with TestClient(v.app,headers=KEY) as c:
        barrier=threading.Barrier(100)
        def submit(i):
            barrier.wait(timeout=15);return c.post('/api/v2/extract',files={'file':('doc.png',img,'image/png')},data={'prompt':'read'})
        try:
            with ThreadPoolExecutor(max_workers=100) as ex: rs=list(ex.map(submit,range(100)))
            assert {r.status_code for r in rs}=={202}; assert entered.wait(3)
            jobs=[r.json() for r in rs];assert len({j['job_id'] for j in jobs})==100
            assert c.post('/api/v2/extract',files={'file':('x.png',img)},data={'prompt':'read'}).status_code==429
            j=jobs[0];assert j['status_url']=='/api/v2/extract/'+j['job_id'] and 'token' not in j
            assert c.get(j['status_url']).status_code==200
            assert c.get('/api/v2/extract/'+'0'*32).status_code==404
        finally:done.set()
        for job in jobs:
            for _ in range(150):
                r=c.get('/api/v2/extract/'+job['job_id']);assert r.status_code==200
                if r.json()['status']=='completed':break
                time.sleep(.02)
            assert r.json()['result']['mode']=='custom'


def test_restart_recovers_running_job_and_releases_upload(tmp_path):
    import sqlite3
    from fastapi import HTTPException
    from app.v2_queue import Queue
    from starlette.datastructures import UploadFile
    path=tmp_path/'recovery.db'; gate=threading.BoundedSemaphore(1); gate.acquire()
    def process(raw,*args):raise HTTPException(422,'invalid_document')
    q=Queue(path,gate,process)
    job=q.submit(UploadFile(io.BytesIO(b'%PDF-bad')),'client-a',{'prompt':'read'});q.close()
    with sqlite3.connect(path) as con:con.execute("UPDATE jobs SET state='running',attempts=1")
    gate.release();q=Queue(path,gate,process)
    try:
        for _ in range(100):
            state=q.status(job['job_id'],'client-a')
            if state['status']=='failed':break
            time.sleep(.02)
        assert state['error']['detail']=='invalid_document'
        with sqlite3.connect(path) as con:
            assert con.execute('SELECT attempts,raw FROM jobs').fetchone()==(2,None)
    finally:q.close()


def test_only_queued_extract_routes_remain(tmp_path,monkeypatch):
    monkeypatch.setenv('V2_QUEUE_DB',str(tmp_path/'routes.db'))
    paths=set(v.app.openapi()['paths'])
    assert paths=={'/api/v2/extract','/api/v2/extract/{job_id}','/api/v2/extract/{job_id}/cancel','/api/v2/admin/history','/api/v2/admin/history/{job_id}','/api/v2/admin/summary/daily','/api/v2/admin/files','/api/v2/admin/files/{job_id}','/api/v2/admin/files/{job_id}/meta','/api/v2/admin/entrepreneur-misses'}
    with TestClient(v.app,headers=KEY) as c:
        for url in ('/api/v2/ocr','/api/v2/jobs'):
            assert c.post(url,files={'file':('x.png',b'x')}).status_code in (404,405)


def test_extract_job_end_to_end_with_real_pipeline(tmp_path,monkeypatch):
    import json
    monkeypatch.setenv('V2_QUEUE_DB',str(tmp_path/'e2e.db'))
    monkeypatch.setattr(v,'chat',lambda *a,**k: json.dumps({'fields':[{'name':'PO','value':'00042','evidence':'PO 00042'}],'warnings':[]}))
    b=io.BytesIO();Image.new('RGB',(48,48)).save(b,format='PNG')
    with TestClient(v.app,headers=KEY) as c:
        r=c.post('/api/v2/extract',files={'file':('doc.png',b.getvalue(),'image/png')},data={'prompt':'read PO'})
        assert r.status_code==202 and r.headers['Location']==r.json()['status_url']
        j=r.json()
        for _ in range(200):
            s=c.get(j['status_url']).json()
            if s['status'] in ('completed','failed'):break
            time.sleep(.02)
        assert s['status']=='completed' and s['result']['documents'][0]['fields'][0]['value']=='00042'


def test_legacy_queued_row_without_params_fails_cleanly(tmp_path):
    import sqlite3
    path=tmp_path/'legacy.db'
    with sqlite3.connect(path) as con:
        con.execute("""CREATE TABLE jobs(id TEXT PRIMARY KEY, digest TEXT NOT NULL, state TEXT NOT NULL, raw BLOB, owner TEXT, prompt TEXT, result TEXT, error TEXT, ended REAL, attempts INTEGER DEFAULT 0)""")
        con.execute("INSERT INTO jobs(id,digest,state,raw) VALUES('old','legacy','queued',x'00')")
    from app.v2_queue import Queue
    q=Queue(path,threading.BoundedSemaphore(1),v.run_extract)
    try:
        for _ in range(100):
            s=q.status('old','legacy')
            if s['status']=='failed':break
            time.sleep(.02)
        assert s['error']=={'status_code':410,'detail':'job_route_removed'}
    finally:q.close()


def test_every_route_requires_valid_api_key_and_jobs_are_per_key(tmp_path,monkeypatch):
    monkeypatch.setenv('V2_QUEUE_DB',str(tmp_path/'auth.db'))
    monkeypatch.setattr(v,'run_extract',lambda raw,params:{'ok':True})
    b=io.BytesIO();Image.new('RGB',(48,48)).save(b,format='PNG');img=b.getvalue()
    with TestClient(v.app) as c:
        post=lambda h:c.post('/api/v2/extract',files={'file':('d.png',img)},data={'prompt':'read'},headers=h)
        assert post({}).status_code==401 and post({'X-API-Key':'wrong'}).status_code==401
        r=post(KEY);assert r.status_code==202;url=r.json()['status_url']
        assert c.get(url).status_code==401 and c.get(url,headers={'X-API-Key':'wrong'}).status_code==401
        assert c.get(url,headers={'X-API-Key':'test-key-b'}).status_code==404
        for _ in range(100):
            s=c.get(url,headers=KEY).json()
            if s['status']=='completed':break
            time.sleep(.02)
        assert s['result']=={'ok':True}
        monkeypatch.setenv('V2_API_KEYS','')
        assert c.get(url,headers=KEY).status_code==503


def test_cancel_queued_running_and_finished(tmp_path,monkeypatch):
    monkeypatch.setenv('V2_QUEUE_DB',str(tmp_path/'cancel.db'))
    entered=threading.Event();release=threading.Event()
    def process(raw,params):
        if params['prompt']=='slow':entered.set();release.wait(10)
        return {'prompt':params['prompt']}
    monkeypatch.setattr(v,'run_extract',process)
    b=io.BytesIO();Image.new('RGB',(48,48)).save(b,format='PNG');img=b.getvalue()
    def wait(c,url,want):
        for _ in range(200):
            s=c.get(url,headers=KEY).json()
            if s['status'] in want:return s
            time.sleep(.02)
        raise AssertionError(s)
    with TestClient(v.app,headers=KEY) as c:
        post=lambda p:c.post('/api/v2/extract',files={'file':('d.png',img)},data={'prompt':p}).json()['status_url']
        running=post('slow');assert entered.wait(3);queued=post('fast')
        assert c.post(queued+'/cancel').json()['status']=='cancelled'
        assert c.post(running+'/cancel',headers={'X-API-Key':'test-key-b'}).status_code==404
        assert c.post(running+'/cancel',headers={'X-API-Key':'x'}).status_code==401
        assert c.post(running+'/cancel').json()['status']=='cancelling'
        release.set()
        s=wait(c,running,('cancelled','completed'));assert s=={'job_id':running.rsplit('/',1)[1],'status':'cancelled'}
        assert wait(c,queued,('cancelled','completed'))['status']=='cancelled'
        done=post('done');assert wait(c,done,('completed',))['result']=={'prompt':'done'}
        r=c.post(done+'/cancel');assert r.status_code==409 and r.json()['detail']['status']=='completed'
        assert c.post(queued+'/cancel').json()['status']=='cancelled'


def _queue_with(tmp_path,process,size=1):
    from app.v2_queue import Queue
    from starlette.datastructures import UploadFile
    gate=threading.BoundedSemaphore(size);gate.acquire() if size==1 else None
    q=Queue(tmp_path/'fair.db',gate,process)
    submit=lambda client,tag:q.submit(UploadFile(io.BytesIO(b'%PDF-'+tag.encode())),client,{'prompt':tag})['job_id']
    return q,gate,submit


def test_scheduling_alternates_between_clients(tmp_path):
    order=[]
    def process(raw,params):order.append(params['prompt']);return {}
    q,gate,submit=_queue_with(tmp_path,process)
    try:
        for i in range(4):submit('A','a%d'%i)          # A floods first
        for i in range(2):submit('B','b%d'%i)          # B arrives later
        gate.release()
        for _ in range(300):
            if len(order)==6:break
            time.sleep(.02)
        assert order==['a0','b0','a1','b1','a2','a3']
    finally:q.close()


def test_concurrency_two_runs_two_jobs_at_once(tmp_path):
    active=[];peak=[0];both=threading.Event();release=threading.Event()
    def process(raw,params):
        active.append(1);peak[0]=max(peak[0],len(active))
        if len(active)==2:both.set()
        release.wait(5);active.pop();return {}
    q,gate,submit=_queue_with(tmp_path,process,size=2)
    try:
        ids=[submit('A','x%d'%i) for i in range(3)]
        assert both.wait(3) and peak[0]==2
        time.sleep(.2);assert peak[0]==2   # third job waits for a free slot
        release.set()
        for _ in range(300):
            if all(q.status(j,'A')['status']=='completed' for j in ids):break
            time.sleep(.02)
        assert all(q.status(j,'A')['status']=='completed' for j in ids)
    finally:q.close()
