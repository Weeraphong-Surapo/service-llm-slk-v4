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


def test_token_repeat_retries_reader_with_smaller_image(monkeypatch):
    im=v.Image.new('RGB',(2054,2904),'white'); buf=io.BytesIO();im.save(buf,format='PNG');sizes=[]
    def simulate(req,timeout):
        msg=json.loads(req.data)['messages'][-1]; sizes.append(v.Image.open(io.BytesIO(v.base64.b64decode(msg['images'][0]))).size)
        if len(sizes)==1:raise HTTPError(req.full_url,500,'upstream',{},io.BytesIO(b'{"error":"prediction aborted, token repeat limit reached"}'))
        return io.BytesIO(b'{"done":true,"done_reason":"stop","message":{"content":"ok"}}')
    monkeypatch.setattr(v,'urlopen',simulate)
    assert v.transcribe(v.base64.b64encode(buf.getvalue()).decode())=='ok'
    assert sizes[0]==im.size and max(sizes[1])<=1800 and len(sizes)==2


@pytest.mark.parametrize('events,status,detail', [([500,500],502,'v2_model_inference_failed'),([404],503,'v2_model_not_found'),([TimeoutError()],504,'v2_model_timeout'),([URLError('offline')],503,'v2_model_unavailable')])
def test_failure_is_bounded_and_classified(monkeypatch,events,status,detail):
    calls,run=invoke(monkeypatch,events)
    with pytest.raises(HTTPException) as e: run()
    assert (e.value.status_code,e.value.detail)==(status,detail);assert len(calls)==len(events)


def _stream(chunks):
    lines=[json.dumps({'message':{'content':c},'done':False}) for c in chunks]+[json.dumps({'message':{'content':''},'done':True,'done_reason':'stop'})]
    return io.BytesIO(('\n'.join(lines)+'\n').encode())


def test_looping_detects_repeated_phrase_only():
    assert v.looping('{"a":"x'+' รวม 3 รายการ'*40)
    assert v.looping('{"a":"'+'\n'*400)
    assert not v.looping(json.dumps([{'no':i,'amount':'18.69','discount':'0.00'} for i in range(40)]))


def test_structured_loop_retries_once_with_repeat_penalty(monkeypatch):
    seen=[]
    def simulate(req,timeout):
        body=json.loads(req.data);seen.append(body)
        if len(seen)==1:return _stream(['{"description":"งาน']+[' รวม 3 รายการ']*200)
        return _stream(['{"description":','"งาน"}'])
    monkeypatch.setattr(v,'urlopen',simulate)
    out=v.chat('m','png',[{'role':'user','content':'x'}],{'type':'object'})
    assert out=='{"description":"งาน"}' and len(seen)==2
    assert seen[0]['stream'] and 'repeat_penalty' not in seen[0]['options']
    assert seen[1]['options']['repeat_penalty']==1.1


def test_structured_loop_twice_is_incomplete_output(monkeypatch):
    monkeypatch.setattr(v,'urlopen',lambda req,timeout:_stream(['{"d":"']+['ab']*400))
    with pytest.raises(HTTPException) as e:v.chat('m','png',[{'role':'user','content':'x'}],{'type':'object'})
    assert e.value.detail=='v2_incomplete_model_output'


def test_structured_length_retries_with_penalty(monkeypatch):
    seen=[]
    def simulate(req,timeout):
        seen.append(json.loads(req.data))
        if len(seen)==1:return io.BytesIO(json.dumps({'message':{'content':'{"a":'},'done':True,'done_reason':'length'}).encode())
        return _stream(['{"a":1}'])
    monkeypatch.setattr(v,'urlopen',simulate)
    assert v.chat('m','png',[{'role':'user','content':'x'}],{'type':'object'})=='{"a":1}' and len(seen)==2


class _SlowStream:
    """A stream whose clock moves `step` seconds per line: the model keeps writing past the call's budget."""
    def __init__(self, monkeypatch, chunks, step):
        self.lines=[json.dumps({'message':{'content':c},'done':False}).encode() for c in chunks]+[json.dumps({'message':{'content':''},'done':True,'done_reason':'stop'}).encode()]
        self.t=[0.0];monkeypatch.setattr(v.time,'monotonic',lambda:self.t[0]);self.step=step
    def __enter__(self):return self
    def __exit__(self,*a):return False
    def __iter__(self):
        for l in self.lines:
            self.t[0]+=self.step;yield l


def test_runaway_answer_past_the_budget_retries_once_with_repeat_penalty(monkeypatch):
    seen=[]
    def simulate(req,timeout):
        seen.append(json.loads(req.data))
        if len(seen)==1:return _SlowStream(monkeypatch,['{"items":[']+['{"name":"กล่อง %d"},'%i for i in range(400)],1.0)
        return _stream(['{"items":[]}'])
    monkeypatch.setattr(v,'urlopen',simulate)
    assert v.chat('m','png',[{'role':'user','content':'x'}],{'type':'object'})=='{"items":[]}' and len(seen)==2
    assert seen[1]['options']['repeat_penalty']==1.1


def test_no_output_at_all_past_the_budget_is_still_a_timeout(monkeypatch):
    monkeypatch.setattr(v,'urlopen',lambda req,timeout:_SlowStream(monkeypatch,['']*400,1.0))
    with pytest.raises(HTTPException) as e:v.chat('m','png',[{'role':'user','content':'x'}],{'type':'object'})
    assert e.value.detail=='v2_model_timeout'


def test_runaway_twice_is_incomplete_output_not_a_timeout(monkeypatch):
    monkeypatch.setattr(v,'urlopen',lambda req,timeout:_SlowStream(monkeypatch,['{"a":"']+['x%d,'%i for i in range(400)],1.0))
    with pytest.raises(HTTPException) as e:v.chat('m','png',[{'role':'user','content':'x'}],{'type':'object'})
    assert e.value.detail=='v2_incomplete_model_output'
