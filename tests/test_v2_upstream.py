import io, json
from urllib.error import HTTPError, URLError
import pytest
from fastapi import HTTPException
from app import invoice_v2 as v


def invoke(monkeypatch, sequence):
    calls=[]
    def simulate(req, timeout):
        calls.append(req)
        event=sequence[len(calls)-1]
        if isinstance(event,Exception):raise event
        if isinstance(event,int):raise HTTPError(req.full_url,event,'upstream',{},io.BytesIO(b'{"error":"private input"}'))
        return io.BytesIO(json.dumps({'done':True,'done_reason':'stop','message':{'content':event}}).encode())
    monkeypatch.setattr(v,'urlopen',simulate)
    monkeypatch.setattr(v.time,'sleep',lambda _:None)
    return calls,lambda:v.chat('test-reader','png',[{'role':'user','content':'test'}])


def test_transient_500_recovers(monkeypatch):
    calls,run=invoke(monkeypatch,[500,'ok']);assert run()=='ok';assert len(calls)==2


@pytest.mark.parametrize('events,status,detail', [([500,500],502,'v2_model_inference_failed'),([404],503,'v2_model_not_found'),([TimeoutError()],504,'v2_model_timeout'),([URLError('offline')],503,'v2_model_unavailable')])
def test_failure_is_bounded_and_classified(monkeypatch,events,status,detail):
    calls,run=invoke(monkeypatch,events)
    with pytest.raises(HTTPException) as e: run()
    assert (e.value.status_code,e.value.detail)==(status,detail);assert len(calls)==len(events)
