"""Integration: the OCR-first pipeline end to end with a fake OCR engine and a fake model server."""
import io
import json

import pytest
from fastapi import HTTPException
from PIL import Image

from app import invoice_v2 as v
from app import v2_metrics
from app import v2_ocr as O

PROMPT = ('อ่านใบกำกับภาษี โครงสร้าง JSON ที่ต้องการ: {"document_number":string|null,"seller":{"tax_id":string|null},'
          '"items":[{"description":string|null,"quantity":number|null,"unit_price":number|null,"amount":number|null}],'
          '"summary":{"total_amount":number|null,"vat_amount":number|null,"grand_total":number|null}}')
LINES = [('ใบกำกับภาษี TAX INVOICE', (300, 40, 700, 80), 0.99), ('เลขประจำตัวผู้เสียภาษี 0105550090936', (40, 100, 600, 130), 0.97),
         ('เลขที่', (700, 160, 760, 190), 0.99), ('1V690230', (780, 160, 900, 190), 0.90),
         ('ลำดับ', (40, 300, 90, 330), 0.99), ('รายการ', (300, 300, 380, 330), 0.99), ('จำนวน', (560, 300, 620, 330), 0.99),
         ('ราคาต่อหน่วย', (660, 300, 780, 330), 0.99), ('จำนวนเงิน', (840, 300, 950, 330), 0.99),
         ('1', (55, 400, 65, 430), 0.99), ('งานย้ายเครื่องจักร', (120, 400, 420, 430), 0.96), ('1 งาน', (565, 400, 615, 430), 0.9),
         ('10,000.00', (680, 400, 780, 430), 0.99), ('10,000.00', (850, 400, 950, 430), 0.99),
         ('รวมจำนวนเงิน TOTAL AMOUNT', (560, 900, 800, 930), 0.98), ('10,000.00', (840, 900, 950, 930), 0.99),
         ('ภาษีมูลค่าเพิ่ม VAT', (560, 940, 800, 970), 0.98), ('700.00', (840, 940, 950, 970), 0.99),
         ('GRAND TOTAL', (560, 980, 800, 1010), 0.98), ('10,700.00', (840, 980, 950, 1010), 0.99)]


class FakeOCR:
    name = 'paddleocr'

    def __init__(self, lines):
        self.lines = lines

    def read(self, im):
        return [(t, b, c, None) for t, b, c in self.lines]


def png():
    im = Image.new('RGB', (1000, 1400), 'white'); buf = io.BytesIO(); im.save(buf, format='PNG'); return buf.getvalue()


@pytest.fixture
def hybrid(monkeypatch):
    monkeypatch.setenv('V2_PIPELINE', 'hybrid'); monkeypatch.setenv('V2_POSTCHECK', '1')
    calls = []

    def fake_chat(model, img, messages, schema=None, **k):
        calls.append({'image': img is not None, 'text': messages[-1]['content'], 'keys': list((schema or {}).get('properties', {}))})
        keys = calls[-1]['keys']
        if img is None:  # schema mapper: answers from the OCR text it was given
            assert 'OCR text of the page' in messages[-1]['content']
            if keys == ['items']:
                return json.dumps({'items': [{'description': 'งานย้ายเครื่องจักร', 'quantity': 1, 'unit_price': 10000.0, 'amount': 10000.0}]})
            return json.dumps({'document_number': '1V690230', 'seller': {'tax_id': '0105550090936'},
                               'summary': {'total_amount': 10000.0, 'vat_amount': 700.0, 'grand_total': 10700.0}})
        return json.dumps({'candidates': ['IV690230'], 'evidence': 'serif I', 'confidence': 0.9})
    monkeypatch.setattr(v, 'chat', fake_chat)
    monkeypatch.setattr(O, 'provider', lambda name=None: FakeOCR(LINES))
    return calls


def test_hybrid_returns_caller_schema_and_audit(hybrid):
    m = v2_metrics.begin()
    out = v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast', 'include_evidence': True})
    r = out['result']
    assert set(r) == {'document_number', 'seller', 'items', 'summary'}
    assert r['document_number'] == 'IV690230' and r['summary']['grand_total'] == 10700.0 and len(r['items']) == 1
    ch = out['corrections'][0]['changes'][0]
    assert ch['from'] == '1V690230' and ch['to'] == 'IV690230' and ch['source'] == 'vlm_candidate+rule'
    assert out['pipeline'] == 'hybrid' and out['ocr'][0]['blocks'][0]['bbox_norm'][0] == 0.3
    mapper = [c for c in hybrid if not c['image']]; crops = [c for c in hybrid if c['image']]
    assert len(mapper) == 2 and len(crops) == 1  # header + items mapping, one crop for the document number
    d = m.as_dict()
    assert d['pipeline'] == 'hybrid' and d['vlm_calls'] == 1 and d['corrections'] == 1 and d['ocr_blocks'] == len(LINES)


def test_hybrid_plain_result_without_evidence(hybrid):
    v2_metrics.begin()
    out = v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast', 'include_evidence': False})
    assert out['document_number'] == 'IV690230' and 'corrections' not in out


def test_poor_ocr_page_uses_full_page_vlm(monkeypatch, hybrid):
    monkeypatch.setattr(O, 'provider', lambda name=None: FakeOCR([('x', (0, 0, 5, 5), 0.3)]))
    seen = []
    import app.v2_shaped_extract as S
    def page_vlm(raw, task, schema, images, transcribe, chat, **k):
        seen.append(next(images(raw)))
        return {'result': {'document_number': 'IV1', 'seller': {'tax_id': None}, 'items': [],
                           'summary': {'total_amount': None, 'vat_amount': None, 'grand_total': None}}, 'description_audit': []}
    monkeypatch.setattr(S, 'extract_shaped', page_vlm)
    m = v2_metrics.begin()
    out = v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast', 'include_evidence': True})
    assert out['result']['document_number'] == 'IV1' and out['page_routes'][0]['route'] == 'vlm_page_fallback:poor_ocr'
    assert len(seen) == 1 and m.page_fallbacks == 1


def test_vlm_disabled_never_sends_images(monkeypatch, hybrid):
    monkeypatch.setenv('V2_VLM_ENABLED', '0')
    v2_metrics.begin()
    out = v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast', 'include_evidence': True})
    assert not any(c['image'] for c in hybrid) and out['result']['document_number'] == '1V690230'


def test_mapper_output_mismatch_without_fallback_fails_cleanly(monkeypatch, hybrid):
    monkeypatch.setenv('V2_VLM_ENABLED', '0')
    monkeypatch.setattr(v, 'chat', lambda *a, **k: json.dumps({'wrong': 1}))
    v2_metrics.begin()
    with pytest.raises(HTTPException) as e:
        v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast'})
    assert e.value.detail == 'v2_mapper_output_schema_mismatch'


def test_vlm_pipeline_is_still_the_default(monkeypatch):
    monkeypatch.delenv('V2_PIPELINE', raising=False)
    import app.v2_shaped_extract as S
    monkeypatch.setattr(S, 'extract_shaped', lambda *a, **k: {'path': 'vlm'})
    assert v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast'}) == {'path': 'vlm'}


def test_auto_routes_statement_schemas_to_hybrid(monkeypatch):
    monkeypatch.setenv('V2_PIPELINE', 'auto')
    import app.v2_shaped_extract as S
    import app.v2_hybrid as H
    monkeypatch.setattr(S, 'extract_shaped', lambda *a, **k: {'path': 'vlm'})
    monkeypatch.setattr(H, 'extract_hybrid', lambda *a, **k: {'path': 'hybrid'})
    stmt = 'อ่าน statement โครงสร้าง JSON ที่ต้องการ: {"transactions":[{"date":string|null,"withdrawal":number|null,"deposit":number|null,"balance":number|null}]}'
    assert v.run_extract(png(), {'prompt': stmt, 'speed': 'fast'}) == {'path': 'hybrid'}
    assert v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast'}) == {'path': 'vlm'}


def test_ocr_verify_fixes_vlm_value_only_with_ocr_proof(monkeypatch):
    monkeypatch.setenv('V2_PIPELINE', 'vlm'); monkeypatch.setenv('V2_OCR_VERIFY', '1')
    monkeypatch.setattr(O, 'provider', lambda name=None: FakeOCR(LINES))
    import app.v2_shaped_extract as S
    vlm = {'document_number': 'TV690230', 'seller': {'tax_id': None}, 'items': [],
           'summary': {'total_amount': 10000.0, 'vat_amount': 700.0, 'grand_total': 10700.0}}
    LINES2 = [l if l[0] != '1V690230' else ('1V690230', l[1], 0.95) for l in LINES]
    monkeypatch.setattr(O, 'provider', lambda name=None: FakeOCR(LINES2))
    monkeypatch.setattr(S, 'extract_shaped', lambda *a, **k: {'result': json.loads(json.dumps(vlm)), 'description_audit': []})
    m = v2_metrics.begin()
    out = v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast', 'include_evidence': True})
    r = out['result']
    assert r['document_number'] == 'IV690230'          # VLM T + OCR 1 at the same glyph = I
    assert r['seller']['tax_id'] == '0105550090936'    # empty VLM value, one valid id printed on the page
    reasons = [c['reason'] for p in out['corrections'] for c in p['changes']]
    assert 'document_number_ocr_lookalike' in reasons and 'tax_id_from_ocr_checksum_side' in reasons
    assert all(c['source'] == 'ocr+rule' for p in out['corrections'] for c in p['changes'])
    assert m.pipeline == 'vlm+ocr'
    plain = v.run_extract(png(), {'prompt': PROMPT, 'speed': 'fast', 'include_evidence': False})
    assert plain['document_number'] == 'IV690230' and 'corrections' not in plain


def test_account_number_in_a_row_is_not_checked_as_tax_id():
    from app.v2_hybrid import _party_ids
    rec = {'seller': {'tax_id': '0105550090936'}, 'transactions': [{'description': '014-0663036995', 'amount': 1.0}], 'ref': '0105550090937'}
    assert set(_party_ids(rec)) == {('seller', 'tax_id'), ('ref',)}


def test_hidden_seller_key_is_asked_used_and_removed(monkeypatch):
    monkeypatch.setenv('V2_PIPELINE', 'vlm'); monkeypatch.setenv('V2_OCR_VERIFY', '1'); monkeypatch.setenv('V2_VERIFY_CROPS', '0')
    lines = [('เลขประจำตัวผู้เสียภาษีอากร 0105550090936', (40, 150, 800, 180), 0.99), ('เลขที่ IV690230', (1500, 150, 1900, 180), 0.99),
             ('นามผู้ซื้อ บริษัท สยามฟู้ดส์', (40, 200, 700, 230), 0.99), ('เลขประจำตัวผู้เสียภาษีอากร 0745539002982', (40, 330, 800, 360), 0.99)]
    monkeypatch.setattr(O, 'provider', lambda name=None: FakeOCR(lines))
    prompt = ('อ่านใบขาย โครงสร้าง JSON ที่ต้องการ: {"document":{"doc_no":string|null,"tax_no":string|null,'
              '"buyer_tax_id":string|null,"ar_code":string|null}}')
    seen = {}
    import app.v2_shaped_extract as S
    def vlm(raw, task, schema, *a, **k):
        seen['task'], seen['keys'] = task, list(schema['properties']['document']['properties'])
        return {'result': {'document': {'doc_no': 'IV690230', 'tax_no': 'IV690230', 'buyer_tax_id': '0105550090936',
                                        'ar_code': '0105550090936', '_seller_tax_id': '0105550090936'}}, 'description_audit': []}
    monkeypatch.setattr(S, 'extract_shaped', vlm)
    v2_metrics.begin()
    out = v.run_extract(png(), {'prompt': prompt, 'speed': 'fast', 'include_evidence': True})
    d = out['result']['document']
    assert '_seller_tax_id' in seen['keys'] and '_seller_tax_id' in seen['task']
    assert set(d) == {'doc_no', 'tax_no', 'buyer_tax_id', 'ar_code'}          # the caller's schema, unchanged
    assert d['buyer_tax_id'] == '0745539002982' and d['ar_code'] == '0745539002982'
    assert all('_seller' not in c['field'] for p in out['corrections'] for c in p['changes'])
