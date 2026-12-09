import io
import json

from PIL import Image

from app import v2_layout as L
from app import v2_ocr as O
from app import v2_validate as V
from app.v2_exceptions import Handler


def blk(i, text, x0, y0, x1, y1, conf=0.95):
    return O.OCRBlock(f'b{i}', text, (x0, y0, x1, y1), conf, 'paddleocr')


def page(blocks):
    im = Image.new('RGB', (1000, 1400), 'white'); buf = io.BytesIO(); im.save(buf, format='PNG')
    return O.OCRPage(1, 1000, 1400, 300, buf.getvalue(), blocks)


def test_locate_numbers_ids_dates_and_text():
    pg = page([blk(1, 'IV690230', 0, 0, 10, 10, 0.88), blk(2, '120,000.00', 0, 20, 10, 30), blk(3, '72,000.0f', 0, 40, 10, 50, 0.93),
               blk(4, '3 1018 00812 46 2', 0, 60, 10, 70), blk(5, 'วันที่ 04/09/2569', 0, 80, 10, 90), blk(6, 'บริษัท สยามฟู้ดส์ จำกัด', 0, 100, 10, 110)])
    assert V.locate(120000.0, pg)['status'] == 'exact'
    assert V.locate(72000, pg)['status'] == 'near'  # matched through OCR noise: needs a re-read
    assert V.locate(99.5, pg)['status'] == 'unsupported'
    e = V.locate('IV690230', pg); assert e['status'] == 'exact' and e['confidence'] == 0.88
    assert V.locate('3101800812462', pg)['status'] == 'exact'
    assert V.locate('04/09/2026', pg)['status'] == 'exact'  # Buddhist-era year on the page
    assert V.locate('สยามฟู้ดส์', pg)['status'] == 'exact'


def test_pattern_fix_accepts_only_class_valid_confusions():
    assert V.pattern_fix('1V690230', 'IV690230') == 'validated_by_document_pattern'
    assert V.pattern_fix('T12607-02760', 'TI2607-02760') == 'validated_by_document_pattern'
    assert V.pattern_fix('P12026070129', 'PJ2026070129') == 'validated_by_document_pattern'
    assert V.pattern_fix('V0-2026-09-642', 'VO-2026-09-642') == 'validated_by_document_pattern'
    assert V.pattern_fix('IV.2026/309S', 'IV.2026/3095') == 'validated_by_document_pattern'
    assert V.pattern_fix('V69100018', 'JV69100018') == 'leading_character_restored'
    assert V.pattern_fix('IV690230', 'TV690230') is None      # letter for letter: no rule decides
    assert V.pattern_fix('IV690230', 'IV690231') is None      # a different digit is a different number
    assert V.pattern_fix('IV690230', 'I1690230') is None      # a digit may not replace a prefix letter


def test_tax_id_decision_requires_checksum_and_other_party():
    assert V.decide_tax_id('0105550090937', ['0105550090936']) == '0105550090936'
    assert V.decide_tax_id('0105550090937', ['0105550090936'], other_id='0105550090936') is None
    assert V.decide_tax_id('0105550090937', ['0105550090935']) is None


def test_balance_chain_detects_breaks_by_column_names():
    rec = {'transactions': [{'date': '01', 'withdrawal': None, 'deposit': None, 'balance': 7075.78},
                            {'date': '02', 'withdrawal': 200.0, 'deposit': None, 'balance': 6875.78},
                            {'date': '03', 'withdrawal': None, 'deposit': 3000.0, 'balance': 9875.78},
                            {'date': '04', 'withdrawal': 9000.0, 'deposit': None, 'balance': 857.78}]}
    assert [(k, i) for k, i, _ in V.balance_breaks(rec)] == [('transactions', 3)]


def test_summary_and_item_equations():
    assert V.summary_equation({'summary': {'total_amount': 100.0, 'vat_amount': 7.0, 'grand_total': 107.0}})[1]
    assert not V.summary_equation({'summary': {'total_amount': 100.0, 'vat_amount': 7.0, 'grand_total': 170.0}})[1]
    assert V.summary_equation({'SumOfItemAmount': 1.0}) is None
    assert not V.item_equation({'quantity': 3, 'unit_price': 24.0, 'amount': 7200.0})[3]


class FakeChat:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, model, img, messages, schema=None, **k):
        self.calls.append(messages[-1]['content'])
        return json.dumps(self.replies.pop(0))


def handler_for(pg, chat, **k):
    return Handler(pg, L.parse(pg), chat, enabled=True, max_calls=k.get('max_calls', 6), threshold=0.85)


def test_identifier_fix_by_pattern_and_audit_trail():
    pg = page([blk(1, 'เลขที่', 600, 100, 660, 130), blk(2, '1V690230', 680, 100, 800, 130, 0.9)])
    chat = FakeChat([{'candidates': ['เลขที่ IV690230'], 'evidence': 'I with serifs', 'confidence': 0.9}])
    h = handler_for(pg, chat); rec = {'document_number': '1V690230'}
    h.identifier(rec, ('document_number',), V.locate('1V690230', pg))
    assert rec['document_number'] == 'IV690230'
    c = h.corrections[0]
    assert c['original_value'] == '1V690230' and c['corrected_value'] == 'IV690230' and c['source'] == 'vlm_candidate+rule'
    assert c['from'] == '1V690230' and c['to'] == 'IV690230'  # existing corrections format kept
    assert '1V690230' not in chat.calls[0]  # the VLM is not shown the value it checks


def test_identifier_disagreement_without_rule_is_review_not_change():
    pg = page([blk(1, 'IV690230', 680, 100, 800, 130, 0.97)])
    h = handler_for(pg, FakeChat([{'candidates': ['TV690230'], 'evidence': None, 'confidence': 0.6}]))
    rec = {'document_number': 'IV690230'}
    h.identifier(rec, ('document_number',), V.locate('IV690230', pg))
    assert rec['document_number'] == 'IV690230' and h.review[0]['reason'] == 'ocr_vlm_disagree'


def test_invalid_tax_id_fixed_only_with_valid_checksum():
    pg = page([blk(1, 'เลขประจำตัวผู้เสียภาษี 0105550090937', 50, 100, 600, 130)])
    h = handler_for(pg, FakeChat([{'candidates': ['0105550090936'], 'evidence': None, 'confidence': 0.9}]))
    rec = {'seller': {'tax_id': '0105550090937'}}
    h.tax_id(rec, ('seller', 'tax_id'), V.locate('0105550090937', pg), '')
    assert rec['seller']['tax_id'] == '0105550090936'
    h2 = handler_for(pg, FakeChat([{'candidates': ['0105550090935'], 'evidence': None, 'confidence': 0.9}]))
    rec2 = {'seller': {'tax_id': '0105550090937'}}
    h2.tax_id(rec2, ('seller', 'tax_id'), V.locate('0105550090937', pg), '')
    assert rec2['seller']['tax_id'] == '0105550090937' and h2.review[0]['reason'] == 'tax_id_invalid_checksum'


def test_equation_reread_changes_one_value_only_when_it_balances():
    pg = page([blk(1, '100.00', 800, 900, 900, 930), blk(2, '7.00', 800, 940, 900, 970), blk(3, '170.00', 800, 980, 900, 1010, 0.7)])
    rec = {'summary': {'total_amount': 100.0, 'vat_amount': 7.0, 'grand_total': 170.0}}
    paths = [('summary', 'total_amount'), ('summary', 'vat_amount'), ('summary', 'grand_total')]
    evs = [V.locate(V.get(rec, p), pg) for p in paths]
    h = handler_for(pg, FakeChat([{'summary_total_amount': 100.0, 'summary_vat_amount': 7.0, 'summary_grand_total': 107.0}]))
    h.amounts(rec, paths, evs, lambda n: abs(n[0] + n[1] - n[2]) < 0.011, 'summary_equation')
    assert rec['summary']['grand_total'] == 107.0 and h.corrections[0]['reason'] == 'summary_equation_reread'
    rec = {'summary': {'total_amount': 100.0, 'vat_amount': 7.0, 'grand_total': 170.0}}
    h = handler_for(pg, FakeChat([{'summary_total_amount': 163.0, 'summary_vat_amount': 7.0, 'summary_grand_total': 170.0}]))
    h.amounts(rec, paths, evs, lambda n: abs(n[0] + n[1] - n[2]) < 0.011, 'summary_equation')
    assert rec['summary']['total_amount'] == 100.0 and h.review[0]['reason'] == 'summary_equation_mismatch'


def test_vlm_budget_and_disable_switch():
    pg = page([blk(1, '1V690230', 680, 100, 800, 130, 0.9)])
    chat = FakeChat([])
    h = Handler(pg, L.parse(pg), chat, enabled=False, max_calls=6, threshold=0.85)
    rec = {'document_number': '1V690230'}
    h.identifier(rec, ('document_number',), V.locate('1V690230', pg))
    assert chat.calls == [] and rec['document_number'] == '1V690230'
    h = Handler(pg, L.parse(pg), chat, enabled=True, max_calls=0, threshold=0.85)
    assert h.ask(['b1'], 'x') is None and chat.calls == []


def test_pattern_fix_prefix_ends_where_both_readings_share_digits():
    assert V.pattern_fix('TI2607-02760', 'T12607-02760') is None   # a digit may not replace the prefix letter I
    assert V.pattern_fix('T12607-02760', 'TI2607-02760') == 'validated_by_document_pattern'


def test_merge_i_from_vlm_and_ocr_readings():
    from app.v2_verify import _merge_i
    assert _merge_i('TV2026100002', '1V2026100002') == 'IV2026100002'
    assert _merge_i('TJ2607-02757', 'T12607-02757') == 'TI2607-02757'
    assert _merge_i('T12607-01295', 'T12607-01295') is None      # both read 1: no evidence for a letter
    assert _merge_i('IV690230', 'IV690231') is None             # a different digit is a different number
    assert _merge_i('TV690230', 'TV690230') is None
