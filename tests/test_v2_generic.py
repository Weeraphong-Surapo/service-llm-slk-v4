import json
from fastapi.testclient import TestClient
from app import invoice_v2 as v


def test_generic_prompt_typed_fields_and_no_profile_switch(monkeypatch):
    rows=[('asset','00047','Asset 00047'),('count',0,'count: 0'),('load',1200.5,'Load: 1,200.50 kg'),('rate',7,'7 %'),('checked',False,'Checkbox explicitly empty'),('stamped',True,'Blue ink stamp in box'),('absent','-','-'),('wrong',200,'1,200.00'),('unseen',True,None)]
    def chat(model,img,messages,schema):
        assert messages[-1]['content'].startswith('--- name:'); return json.dumps(dict(fields=[dict(name=n,value=k,evidence=e) for n,k,e in rows],warnings=[]))
    monkeypatch.setattr(v,'chat',chat);monkeypatch.setattr(v,'images',lambda raw:iter([b'page']))
    res=TestClient(v.app).post('/api/v2/extract',files={'file':('form.png',b'x')},data={'prompt':'--- name: "thai-tax-invoice-to-ar-import" --- extract typed fields'})
    assert res.status_code==200; fields=res.json()['documents'][0]['fields']; values=[f['value'] for f in fields]
    assert values==['00047',0,1200.5,7,False,True,None,None,None]; assert type(values[1]) is int and type(values[4]) is bool


def test_generic_requires_nonblank_prompt():
    c=TestClient(v.app)
    for data in ({},{'prompt':'   '}):
        assert c.post('/api/v2/extract',files={'file':('f.png',b'x')},data=data).status_code==422
