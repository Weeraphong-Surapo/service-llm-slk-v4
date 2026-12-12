"""Durable single-device queue for /api/v2/extract. A job is visible only to the client (API-key digest) that submitted it.

Scheduling is fair across clients: the next job belongs to the client served least recently
(FIFO within a client). Up to gate-size jobs run at once."""
import fcntl
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

MAX_JOBS = 100
TTL = 86400
# Long scans (hundreds of pages) run part by part (app.v2_split); the upload cap is the only size limit.
MAX_BYTES = int(float(os.getenv('V2_MAX_UPLOAD_MB', '100')) * 1024 * 1024)
LOG = logging.getLogger(__name__)


class Queue:
    def __init__(self, path, gpu_gate, process, status_prefix='/api/v2/extract/', history=None, uploads=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.gate, self.process, self.prefix, self.history = gpu_gate, process, status_prefix, history
        self.uploads = uploads
        self.stop, self.wake = threading.Event(), threading.Event()
        self.io = threading.BoundedSemaphore(4)
        with self.db() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute('''CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, digest TEXT NOT NULL,
              state TEXT NOT NULL, raw BLOB, owner TEXT, prompt TEXT, result TEXT, error TEXT,
              ended REAL, attempts INTEGER DEFAULT 0)''')
            c.execute('CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state)')
            cols={r['name'] for r in c.execute('PRAGMA table_info(jobs)')}
            if 'params' not in cols:c.execute('ALTER TABLE jobs ADD COLUMN params TEXT')
            if 'started' not in cols:c.execute('ALTER TABLE jobs ADD COLUMN started REAL')
            if 'stage' not in cols:c.execute('ALTER TABLE jobs ADD COLUMN stage TEXT')
            if 'review' not in cols:c.execute('ALTER TABLE jobs ADD COLUMN review INTEGER')
            c.execute('CREATE INDEX IF NOT EXISTS jobs_client_started ON jobs(digest,started)')
        self.thread = threading.Thread(target=self.worker,daemon=True,name='invoice-gpu-queue')
        self.thread.start()

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path,timeout=30)) as c:
            c.execute('PRAGMA secure_delete=ON'); c.row_factory=sqlite3.Row
            with c: yield c

    def close(self):
        self.stop.set(); self.wake.set(); self.thread.join(timeout=3)

    def _hist(self,event,*args):
        # History and upload storage are best effort: their failures never fail a job.
        for sink in (self.history,self.uploads):
            fn=getattr(sink,event,None) if sink is not None else None
            if fn is None:continue
            try:fn(*args)
            except Exception:LOG.exception('Queue hook %s failed',event)

    def submit(self,file,client,params):
        try:return self._submit(file,client,params)
        except HTTPException as exc:
            self._hist('rejected',client,getattr(file,'filename',None),getattr(file,'_raw_seen',None),file.size,params,exc.status_code,exc.detail)
            raise

    def _submit(self,file,client,params):
        if file.size is not None and file.size>MAX_BYTES:raise HTTPException(413,'upload_too_large')
        with self.io, self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running','cancelling')").fetchone()[0]>=MAX_JOBS:
                raise HTTPException(429,'v2_queue_full',headers={'Retry-After':'10'})
            raw=file.file.read(MAX_BYTES+1)
            try:file._raw_seen=raw[:MAX_BYTES]
            except AttributeError:pass
            if len(raw)>MAX_BYTES:raise HTTPException(413,'upload_too_large')
            if not raw.startswith((b'%PDF-',b'\x89PNG\r\n\x1a\n',b'\xff\xd8\xff')):raise HTTPException(422,'invalid_document')
            job=uuid.uuid4().hex
            c.execute("INSERT INTO jobs(id,digest,state,raw,params) VALUES(?,?,'queued',?,?)",
                      (job,client,raw,json.dumps(params)))
        self._hist('submitted',job,client,raw,params,getattr(file,'filename',None))
        self.wake.set();return {'job_id':job,'status_url':self.prefix+job}

    def status(self,job,client):
        with self.db() as c:
            r=c.execute('SELECT state,result,error,stage,review FROM jobs WHERE id=? AND digest=? AND (ended IS NULL OR ended>?)',(job,client,time.time()-TTL)).fetchone()
        if r is None:raise HTTPException(404,'job_not_found')
        out={'job_id':job,'status':r['state']}
        # Additive fields: the pipeline stage of a running job, and whether a finished OCR-first job needs review.
        if r['state'] in ('running','cancelling') and r['stage']:out['stage']=r['stage']
        if r['state']=='completed' and r['review'] is not None:out['review_required']=bool(r['review'])
        for k in ('result','error'):
            if r[k] is not None:out[k]=json.loads(r[k])
        return out

    def cancel(self,job,client):
        """Queued: cancelled at once. Running: the model call cannot be interrupted, so the job
        is marked cancelling and its result is discarded when that call returns."""
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            r=c.execute('SELECT state FROM jobs WHERE id=? AND digest=? AND (ended IS NULL OR ended>?)',(job,client,time.time()-TTL)).fetchone()
            if r is None:raise HTTPException(404,'job_not_found')
            state=r['state']
            if state=='queued':
                c.execute("UPDATE jobs SET state='cancelled',ended=?,raw=NULL,params=NULL WHERE id=?",(time.time(),job));state='cancelled'
                self._hist('finished',job,'cancelled')
            elif state=='running':
                c.execute("UPDATE jobs SET state='cancelling' WHERE id=?",(job,));state='cancelling'
            elif state not in ('cancelling','cancelled'):
                raise HTTPException(409,{'error':'job_already_finished','status':state})
        return {'job_id':job,'status':state}

    def worker(self):
        # A second deployment using this volume cannot steal an active job.
        with self.path.with_suffix('.lock').open('a') as lock:
            while not self.stop.is_set():
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                except BlockingIOError:self.stop.wait(.5)
            else:return
            with self.db() as c:
                gone=[r[0] for r in c.execute("SELECT id FROM jobs WHERE state='cancelling'")]
                dead=[r[0] for r in c.execute("SELECT id FROM jobs WHERE state='running' AND attempts>=2")]
                c.execute("UPDATE jobs SET state='cancelled',raw=NULL,params=NULL,ended=? WHERE state='cancelling'",(time.time(),))
                c.execute("UPDATE jobs SET state='queued' WHERE state='running' AND attempts<2")
                c.execute("UPDATE jobs SET state='failed',raw=NULL,prompt=NULL,owner=NULL,params=NULL,ended=?,error=? WHERE state='running'",(time.time(),json.dumps('worker_interrupted')))
            for j in gone:self._hist('finished',j,'cancelled')
            for j in dead:self._hist('finished',j,'failed',None,json.dumps('worker_interrupted'))
            gc=0
            while not self.stop.is_set():
                try:
                    with self.db() as c:
                        if time.monotonic()>=gc:
                            c.execute('DELETE FROM jobs WHERE ended<?',(time.time()-TTL,)); gc=time.monotonic()+60
                    if not self.gate.acquire(timeout=.5):continue
                    try:claimed=self.claim()
                    except BaseException:self.gate.release();raise
                    if claimed is None:
                        self.gate.release();self.wake.wait(.5);self.wake.clear();continue
                    threading.Thread(target=self.run_claimed,args=claimed,daemon=True,name='invoice-job').start()
                except sqlite3.Error:
                    LOG.exception('Queue storage error');self.stop.wait(1)

    def claim(self):
        """Atomically pick and mark running the queued job of the least recently served client."""
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            head=c.execute('''SELECT id FROM jobs q WHERE state='queued'
              ORDER BY COALESCE((SELECT MAX(started) FROM jobs s WHERE s.digest=q.digest),0), rowid LIMIT 1''').fetchone()
            if head is None:return None
            c.execute("UPDATE jobs SET state='running',attempts=attempts+1,started=? WHERE id=?",(time.time(),head['id']))
            r=c.execute('SELECT raw,params,digest FROM jobs WHERE id=?',(head['id'],)).fetchone()
        self._hist('started',head['id'])
        return head['id'],r['raw'],r['params'],r['digest']

    def run_claimed(self,job,raw,params_json,client=None):
        try:self.run_job(job,raw,params_json,client)
        finally:self.gate.release();self.wake.set()

    def _stage(self,job,stage):
        with self.db() as c:c.execute("UPDATE jobs SET stage=? WHERE id=? AND state IN ('running','cancelling')",(stage,job))

    def _cancelling(self,job):
        try:
            with self.db() as c:return c.execute('SELECT state FROM jobs WHERE id=?',(job,)).fetchone()['state']=='cancelling'
        except sqlite3.Error:return False

    def run_job(self,job,raw,params_json,client=None):
        r={'raw':raw,'params':params_json}
        from . import v2_metrics
        m=v2_metrics.begin(lambda stage:self._stage(job,stage))
        m.cancelled=lambda:self._cancelling(job)
        m.client=client
        try:
            params=json.loads(r['params']) if r['params'] else None
            result=json.dumps(jsonable_encoder(self.process(r['raw'],params)));error=None;state='completed'
        except HTTPException as exc:
            result=None;error=json.dumps({'status_code':exc.status_code,'detail':exc.detail});state='failed'
        except Exception:
            LOG.exception('Queue job processing failed');result=None;error=json.dumps('internal_error');state='failed'
        with self.db() as c:
            if c.execute("SELECT state FROM jobs WHERE id=?",(job,)).fetchone()['state']=='cancelling':state,result,error='cancelled',None,None
            review=int(m.review_fields>0) if m.pipeline=='hybrid' and state=='completed' else None
            c.execute('UPDATE jobs SET state=?,ended=?,result=?,error=?,raw=NULL,owner=NULL,prompt=NULL,params=NULL,stage=NULL,review=? WHERE id=?',(state,time.time(),result,error,review,job))
        v2_metrics.end()
        self._hist('finished',job,state,result,error)
        if m.pipeline:self._hist('metrics',job,m.as_dict())
