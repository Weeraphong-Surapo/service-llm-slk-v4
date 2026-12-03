import json, io
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app import invoice_v2 as v


def test_retry_reader_only_for_length(monkeypatch):
    seen=[]
    def upstream(req, timeout):
        seen.append(json.loads(req.data)); hit=len(seen)==1
        return io.BytesIO(json.dumps(dict(done=True,done_reason='length' if hit else 'stop',message={'content':'partial' if hit else 'confirmed'})).encode())
    monkeypatch.setattr(v,'urlopen',upstream)
    assert v.transcribe('image')=='confirmed'
    assert len(seen)==2 and seen[1]['options']['num_predict']>seen[0]['options']['num_predict']


def test_packet_retains_success_after_bad_page(monkeypatch):
    monkeypatch.setattr(v,'images',lambda raw: iter([1,2,3]))
    def run(img,owner):
        assert not owner
        if img==2:raise HTTPException(502,'v2_incomplete_model_output')
        party={'name':None,'tax_id':None,'branch_code':None}
        return v.Candidate(doc_type='unknown',number=str(img),date=None,seller=party,buyer=party,items=[],subtotal_net=None,vat_amount=None,total_amount=None,warnings=[]),str(img)
    monkeypatch.setattr(v,'extract',run)
    res=TestClient(v.app).post('/api/v2/ocr',files={'file':('p.pdf',b'x')},data={'owner_tax_id':''});assert res.status_code==200
    docs=res.json()['documents'];assert [d['number'] for d in docs]==['1',None,'3']; assert docs[1]['page']==2 and docs[1]['review_required'] and 'v2_incomplete_model_output' in docs[1]['warnings']
