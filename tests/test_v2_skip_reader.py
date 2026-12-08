import io, json
from PIL import Image
from app import invoice_v2 as v


def _png():
    b=io.BytesIO();Image.new('RGB',(64,64),'white').save(b,format='PNG');return b.getvalue()


def _run(monkeypatch,prompt):
    monkeypatch.setenv('V2_FORCE_FAST','0')
    reads=[]
    monkeypatch.setattr(v,'transcribe',lambda img:reads.append(1) or '')
    def chat(model,img,messages,schema=None,**k):
        return json.dumps({k:[] if s.get('type')=='array' else None for k,s in schema['properties'].items()})
    monkeypatch.setattr(v,'chat',chat)
    v.run_extract(_png(),{'prompt':prompt,'speed':'thorough'})
    return len(reads)


def test_header_only_schema_skips_full_page_reader(monkeypatch):
    assert _run(monkeypatch,'Read. Requested JSON structure: {"document_number":string|null,"grand_total":number|null}')==0


def test_items_schema_still_uses_full_page_reader(monkeypatch):
    assert _run(monkeypatch,'Read. Requested JSON structure: {"items":[{"no":number|null,"amount":number|null}]}')==1


def _run_speed(monkeypatch,speed,force='0'):
    monkeypatch.setenv('V2_FORCE_FAST',force)
    reads=[]
    monkeypatch.setattr(v,'transcribe',lambda img:reads.append(1) or '')
    monkeypatch.setattr(v,'chat',lambda model,img,messages,schema=None,**k:json.dumps({k:[] if s.get('type')=='array' else None for k,s in schema['properties'].items()}))
    v.run_extract(_png(),{'prompt':'Read. Requested JSON structure: {"items":[{"no":number|null,"amount":number|null}]}','speed':speed})
    return len(reads)


def test_fast_skips_reader_thorough_keeps_it(monkeypatch):
    assert _run_speed(monkeypatch,'fast')==0
    assert _run_speed(monkeypatch,'thorough')==1


def test_force_fast_skips_reader_for_every_speed(monkeypatch):
    for speed in ('thorough','adaptive','fast'):
        assert _run_speed(monkeypatch,speed,force='1')==0
