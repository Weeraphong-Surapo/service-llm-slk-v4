import io, json
from PIL import Image
from app import invoice_v2 as v


def _png():
    b=io.BytesIO();Image.new('RGB',(64,64),'white').save(b,format='PNG');return b.getvalue()


def _run(monkeypatch,prompt):
    reads=[]
    monkeypatch.setattr(v,'transcribe',lambda img:reads.append(1) or '')
    def chat(model,img,messages,schema=None,**k):
        return json.dumps({k:[] if s.get('type')=='array' else None for k,s in schema['properties'].items()})
    monkeypatch.setattr(v,'chat',chat)
    v.run_extract(_png(),{'prompt':prompt,'speed':'fast'})
    return len(reads)


def test_header_only_schema_skips_full_page_reader(monkeypatch):
    assert _run(monkeypatch,'Read. Requested JSON structure: {"document_number":string|null,"grand_total":number|null}')==0


def test_items_schema_still_uses_full_page_reader(monkeypatch):
    assert _run(monkeypatch,'Read. Requested JSON structure: {"items":[{"no":number|null,"amount":number|null}]}')==1
