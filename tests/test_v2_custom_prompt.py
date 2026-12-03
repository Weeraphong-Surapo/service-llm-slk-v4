import json
from fastapi.testclient import TestClient
from app import invoice_v2 as v


def test_custom_prompt_uses_image_not_invoice_schema(monkeypatch):
    monkeypatch.setattr(v,'images',lambda raw:iter([b'page1',b'page2']))
    seen=[]
    def chat(model,img,messages,schema):
        seen.append((img,messages[-1]['content'],schema));return json.dumps({'fields':[{'name':'PO','value':'00042','evidence':'PO 00042'}], 'warnings':[]})
    monkeypatch.setattr(v,'chat',chat)
    prompt='ก'*7990+'อ่านเลข PO'
    r=TestClient(v.app).post('/api/v2/ocr',files={'file':('order.pdf',b'x')},data={'prompt':prompt})
    assert r.status_code==200 and r.json()['mode']=='custom' and len(seen)==2
    assert r.json()['documents'][1]['fields'][0]['value']=='00042' and seen[0][1]==prompt and seen[0][0]!=seen[1][0]


def test_whitespace_default_and_prompt_limit(monkeypatch):
    c=TestClient(v.app);r=c.post('/api/v2/ocr',files={'file':('bad.pdf',b'bad')},data={'prompt':'  '});assert r.status_code==422
    r=c.post('/api/v2/ocr',files={'file':('bad.pdf',b'bad')},data={'prompt':'x'*8001});assert r.status_code==422 and isinstance(r.json()['detail'],list)
