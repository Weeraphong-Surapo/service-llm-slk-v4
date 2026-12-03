import io, threading, time
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from PIL import Image
from app import invoice_v2 as v


def test_100_simultaneous_jobs_then_overflow(tmp_path,monkeypatch):
    monkeypatch.setenv('V2_QUEUE_DB',str(tmp_path/'queue.db'))
    done=threading.Event(); entered=threading.Event();active=[]
    def process(raw,owner,prompt):
        active.append(1); assert len(active)==1; entered.set();done.wait(30);active.pop()
        return v.CustomResult(documents=[],page_count=0,processing_time=v.Timing(minutes=0,seconds=0,total_seconds=0))
    monkeypatch.setattr(v,'process_raw',process,raising=False)
    b=io.BytesIO();Image.new('RGB',(48,48)).save(b,format='PNG');img=b.getvalue()
    with TestClient(v.app) as c:
        barrier=threading.Barrier(100)
        def submit(i):
            barrier.wait(timeout=15);return c.post('/api/v2/jobs',files={'file':('doc.png',img,'image/png')},data={'prompt':'read'})
        try:
            with ThreadPoolExecutor(max_workers=100) as ex: rs=list(ex.map(submit,range(100)))
            assert {r.status_code for r in rs}=={202}; assert entered.wait(3)
            jobs=[r.json() for r in rs];assert len({j['job_id'] for j in jobs})==100
            assert c.post('/api/v2/jobs',files={'file':('x.png',img)}).status_code==429
            j=jobs[0];url='/api/v2/jobs/'+j['job_id']; auth={'Authorization':'Bearer '+j['token']}
            assert c.get(url).status_code==404
            assert c.get(url,headers={'Authorization':'Bearer '+jobs[1]['token']}).status_code==404
        finally:done.set()
        for job in jobs:
            for _ in range(150):
                r=c.get('/api/v2/jobs/'+job['job_id'],headers={'Authorization':'Bearer '+job['token']});assert r.status_code==200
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
    job=q.submit(UploadFile(io.BytesIO(b'%PDF-bad')),None,None);q.close()
    with sqlite3.connect(path) as con:con.execute("UPDATE jobs SET state='running',attempts=1")
    gate.release();q=Queue(path,gate,process)
    try:
        for _ in range(100):
            state=q.status(job['job_id'],'Bearer '+job['token'])
            if state['status']=='failed':break
            time.sleep(.02)
        assert state['error']['detail']=='invalid_document'
        with sqlite3.connect(path) as con:
            assert con.execute('SELECT attempts,raw FROM jobs').fetchone()==(2,None)
    finally:q.close()
