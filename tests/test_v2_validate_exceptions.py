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


def _vpage(lines):
    return page([blk(i, t, *bb, conf=c) for i, (t, bb, c) in enumerate(lines, 1)])


def test_verify_second_id_goes_to_empty_party_and_crop_fixes_ids():
    from app.v2_verify import verify
    pg = _vpage([('เลขประจำตัวผู้เสียภาษี: 0105555170342', (100, 100, 700, 130), 0.9),
                 ('เลมที่ผู่เสื้นภาษ: 0105550090936', (100, 900, 700, 930), 0.9)])
    rec = {'seller': {'tax_id': '0105555170342'}, 'buyer': {'tax_id': None}}
    assert [c['reason'] for c in verify(rec, pg)] == ['tax_id_from_ocr_checksum_side'] and rec['buyer']['tax_id'] == '0105550090936'
    pg = _vpage([('เลขประจำตัวผู้เสียภาษี 0105554032248', (100, 100, 700, 130), 0.9),
                 ('เลขประจาดัวยูเดิยลาซี้ 0105550090934', (100, 900, 700, 930), 0.8)])
    rec = {'seller': {'tax_id': '0105554032248'}, 'buyer': {'tax_id': None}}
    asked = []
    ch = verify(rec, pg, read=lambda b, what: asked.append(b.text) or ['0105550090936'])
    assert rec['buyer']['tax_id'] == '0105550090936' and ch[-1]['source'] == 'vlm_candidate+rule' and len(asked) == 1
    rec = {'seller': {'tax_id': '0105554032248'}, 'buyer': {'tax_id': None}}
    verify(rec, pg, read=lambda b, what: ['0105550090935'])   # fails the check digit: not accepted
    assert rec['buyer']['tax_id'] is None


def test_verify_crop_restores_thai_prefix_and_clipped_letter():
    from app.v2_verify import verify
    pg = _vpage([('เลยที่ : ค26000013009705', (100, 300, 700, 330), 0.93)])
    rec = {'document_number': '026000013009705'}
    verify(rec, pg, ('doc',), read=lambda b, what: ['เลขที่ ต26000013009705'])
    assert rec['document_number'] == 'ต26000013009705'
    rec = {'document_number': None}
    verify(rec, pg, ('doc',), read=lambda b, what, **k: ['26000013009705'])   # no prefix letter read: unchanged
    assert rec['document_number'] is None
    pg = _vpage([('เลขที่ (No.) V69101032', (1800, 200, 2300, 230), 0.92)])
    rec = {'document_number': 'V69101032'}
    verify(rec, pg, ('doc',), read=lambda b, what: ['JV69101032'])
    assert rec['document_number'] == 'JV69101032'


def test_second_id_not_given_to_buyer_when_printed_above_the_seller():
    from app.v2_verify import verify
    pg = _vpage([('เลขประจำตัวผู้เสียภาษี0745554000651', (100, 480, 700, 510), 0.95), ('0105549135760', (700, 830, 1000, 860), 0.99)])
    rec = {'seller': {'tax_id': '0105549135760'}, 'buyer': {'tax_id': None}}   # VLM put the customer's id as seller
    verify(rec, pg, ('tax',))
    assert rec['buyer']['tax_id'] is None


def test_thai_prefix_rule_never_touches_a_latin_prefixed_number():
    from app.v2_verify import verify
    pg = _vpage([('เลขที่ 1V2026100002', (100, 300, 700, 330), 0.97)])
    rec = {'document_number': 'IV2026100002'}
    verify(rec, pg, ('doc',), read=lambda b, what: ['V2026100002'])
    assert rec['document_number'] == 'IV2026100002'


def test_buyer_id_in_seller_field_is_moved_by_the_buyer_label():
    from app.v2_verify import verify
    pg = _vpage([('เลขประจำตัวผู้เสียภาษี 0745562010422', (100, 100, 700, 130), 0.97),
                 ('ลูกค้า (CUSTOMER) บริษัท แสงไทย', (100, 400, 700, 430), 0.97),
                 ('เลขประจำตัวผู้เสียภาษี: 0105549135760', (100, 440, 700, 470), 0.97)])
    rec = {'seller': {'tax_id': '0105549135760'}, 'buyer': {'tax_id': None}}
    verify(rec, pg, ('tax',))
    assert rec == {'seller': {'tax_id': '0745562010422'}, 'buyer': {'tax_id': '0105549135760'}}


def test_buyer_id_with_lost_leading_zero_when_seller_id_is_misread_by_ocr():
    from app.v2_verify import verify
    pg = _vpage([('เละติปร:จาคาผ:สนลาย: 0115547002251', (900, 1130, 1500, 1160), 0.78),   # seller id, OCR misread
                 ('เลินที่ฝเพินภาษ: (105550090936', (900, 2010, 1500, 2040), 0.78)])     # buyer id, 0 eaten by "("
    rec = {'seller': {'tax_id': '0115547002851'}, 'buyer': {'tax_id': None}}
    verify(rec, pg, ('tax',))
    assert rec == {'seller': {'tax_id': '0115547002851'}, 'buyer': {'tax_id': '0105550090936'}}
    # Without a tax-id label the 12-digit run is not taken as an id.
    pg = _vpage([('0115547002251', (900, 1130, 1500, 1160), 0.78), ('Ref (105550090936', (900, 2010, 1500, 2040), 0.78)])
    rec = {'seller': {'tax_id': '0115547002851'}, 'buyer': {'tax_id': None}}
    verify(rec, pg, ('tax',))
    assert rec['buyer']['tax_id'] is None


def test_repaired_id_never_fills_a_party_on_its_own():
    from app.v2_verify import verify
    pg = _vpage([('เลขผู้เสียภาษี (105550090936', (900, 2010, 1500, 2040), 0.78)])
    rec = {'seller': {'tax_id': None}, 'buyer': {'tax_id': None}}
    verify(rec, pg, ('tax',))
    assert rec == {'seller': {'tax_id': None}, 'buyer': {'tax_id': None}}


def test_number_fields_holding_a_tax_id_are_fixed_from_the_sibling_or_cleared():
    from app.v2_verify import verify
    lines = [('17', (2239, 320, 2290, 350), 0.99), ('0-36', (2219, 404, 2300, 434), 0.99),
             ('เลขประจำตัวผู้เสียภาษี', (216, 657, 600, 690), 0.99), ('0125567010086', (644, 656, 900, 690), 0.99),
             ('ได้รับเงินจาก', (230, 740, 420, 770), 0.99), ('0105557047106', (2129, 730, 2400, 760), 0.99)]
    pg = _vpage(lines)
    rec = {'document': {'doc_no': '17/0-36', 'tax_no': '0125567010086', 'buyer_tax_id': '0125567010086'}}
    ch = verify(rec, pg, ('doc',))
    assert rec['document'] == {'doc_no': '17/0-36', 'tax_no': '17/0-36', 'buyer_tax_id': '0125567010086'}
    assert ch[0]['reason'] == 'number_field_was_tax_id_used_doc_no' and ch[0]['from'] == '0125567010086'
    rec = {'document': {'doc_no': '0125567010086', 'tax_no': '0105557047106'}}
    verify(rec, pg, ('doc',))
    assert rec['document'] == {'doc_no': None, 'tax_no': None}       # no number to use: empty, not a tax id
    rec = {'document_number': '0105557047106'}
    verify(rec, pg, ('doc',))
    assert rec['document_number'] is None
    rec = {'document': {'doc_no': '17/0-99', 'tax_no': '0125567010086'}}   # sibling not on the page: not copied
    verify(rec, pg, ('doc',))
    assert rec['document']['tax_no'] is None


def _ds_page():
    return _vpage([('17', (2239, 320, 2290, 350), 0.99), ('0-36', (2219, 404, 2300, 434), 0.99),
                   ('ต้นฉบับบิลเงินสด/ใบกำกับภาษี', (1767, 553, 2400, 590), 0.99),
                   ('เลขประจำตัวผู้เสียภาษี', (216, 657, 600, 690), 0.99), ('0125567010086', (644, 656, 900, 690), 0.99),
                   ('เลขประจำตัวผู้เสียภาษี', (2008, 641, 2400, 670), 0.99),
                   ('ได้รับเงินจาก', (230, 740, 420, 770), 0.99), ('บริษัท ดูเอ็กซ์ กรุ้ป จำกัด', (574, 722, 1000, 760), 0.97),
                   ('0105557047106', (2129, 730, 2400, 760), 0.99)], )


def test_customer_box_side_fixes_swapped_ids_and_the_ar_code():
    from app.v2_verify import verify
    page_ = _ds_page(); page_.width = 2550
    rec = {'document': {'seller_tax_id': '0125567010086', 'buyer_tax_id': '0105557047106', 'ar_code': '0105557047106',
                        'buyer_name': 'บริษัท ดูเอ็กซ์ กรุ๊ป จำกัด'}}
    verify(rec, page_, ('tax',))
    d = rec['document']
    assert (d['seller_tax_id'], d['buyer_tax_id'], d['ar_code']) == ('0105557047106', '0125567010086', '0125567010086')
    rec = {'document': {'buyer_tax_id': '0125567010086', 'ar_code': '0125567010086'}}   # already right: untouched
    assert verify(rec, page_, ('tax',)) == []


def test_customer_box_rule_needs_ids_on_opposite_halves():
    from app.v2_verify import verify
    pg = _vpage([('เลขประจำตัวผู้เสียภาษีอากร 0105550090936', (40, 150, 800, 180), 0.99), ('นามผู้ซื้อ คุณณัฐ', (40, 200, 600, 230), 0.99),
                 ('เลขประจำตัวผู้เสียภาษีอากร 3 1018 00812 46 2', (40, 330, 800, 360), 0.99)])
    pg.width = 2000
    rec = {'seller': {'tax_id': '0105550090936'}, 'buyer': {'tax_id': '0105550090936'}}
    before = json.loads(json.dumps(rec))
    from app.v2_verify import fix_sides_by_buyer_box
    from app.v2_layout import group_rows
    ch = []; fix_sides_by_buyer_box(rec, pg, group_rows(pg.blocks), ch)
    assert rec == before and ch == []


def test_tax_invoice_number_gets_lookalike_repair_but_never_a_label_fill():
    from app.v2_verify import verify
    pg = _vpage([('เลขที่', (1500, 100, 1600, 130), 0.99), ('1V690230', (1650, 100, 1900, 130), 0.92)])
    rec = {'document': {'doc_no': 'TV690230', 'tax_no': 'TV690230'}}
    verify(rec, pg, ('doc',))
    assert rec['document'] == {'doc_no': 'IV690230', 'tax_no': 'IV690230'}
    rec = {'document': {'doc_no': 'IV690230', 'tax_no': None}}       # credit sale: tax_no intentionally empty
    verify(rec, pg, ('doc',))
    assert rec['document']['tax_no'] is None


def test_tax_invoice_number_follows_an_ocr_backed_document_number():
    from app.v2_verify import verify
    pg = _vpage([('เลขที่ IV690230', (1500, 100, 1900, 130), 0.95)])
    rec = {'document': {'doc_no': 'IV690230', 'tax_no': 'TV690230'}}
    verify(rec, pg, ('doc',))
    assert rec['document']['tax_no'] == 'IV690230'
    rec = {'document': {'doc_no': 'IV690230', 'tax_no': 'IV690231'}}   # a different number: untouched
    verify(rec, pg, ('doc',))
    assert rec['document']['tax_no'] == 'IV690231'


def test_tax_number_sync_with_glued_label_and_with_a_proven_document_number():
    from app.v2_verify import verify
    pg = _vpage([('เลขที1V690230', (1500, 100, 1900, 130), 0.91)])
    rec = {'document': {'doc_no': 'IV690230', 'tax_no': 'TV690230'}}
    verify(rec, pg, ('doc',))
    assert rec['document']['tax_no'] == 'IV690230'
    pg = _vpage([('เลขที่V690231', (1500, 100, 1900, 130), 0.96)])
    rec = {'document': {'doc_no': 'IV690231', 'tax_no': 'TV690231'}}
    verify(rec, pg, ('doc',))
    assert rec['document']['tax_no'] == 'TV690231'                 # nothing proves the I
    verify(rec, pg, ('doc',), prior=[{'field': 'doc_no', 'from': 'TV690231', 'to': 'IV690231', 'reason': 'document_number_t_to_i_reread_from_crop'}])
    assert rec['document']['tax_no'] == 'IV690231'


def test_same_id_for_both_parties_resolved_by_customer_label_position():
    from app.v2_verify import verify
    pg = _vpage([('เลขประจำตัวผู้เสียภาษีอากร 0105550090936', (40, 150, 800, 180), 0.99),
                 ('นามผู้ซื้อ คุณณัฐชยาน์ พวงคำ', (40, 200, 700, 230), 0.99),
                 ('เลขประจำตัวผู้เสียภาษีอากร 3 1018 00812 46 2', (40, 330, 800, 360), 0.99)])
    pg.width = 2000
    rec = {'document': {'buyer_tax_id': '0105550090936', 'ar_code': '0105550090936', '_seller_tax_id': '0105550090936'}}
    verify(rec, pg, ('tax',))
    assert rec['document']['buyer_tax_id'] == '3101800812462' and rec['document']['ar_code'] == '3101800812462'


def test_ar_code_seller_id_fixed_from_ocr_without_a_seller_field():
    from app.v2_verify import verify
    page_ = _ds_page(); page_.width = 2550
    rec = {'document': {'buyer_tax_id': '0125567010086', 'ar_code': '0105557047106'}}
    verify(rec, page_, ('tax',))
    assert rec['document']['ar_code'] == '0125567010086'


def test_cleared_document_number_is_reread_from_the_header_and_tax_no_follows():
    from app.v2_verify import verify
    page_ = _ds_page(); page_.width = 2550; page_.height = 3300
    asks = []
    def read(block, what, bbox=None, schema=None):
        asks.append(bbox)
        return {'book_no': '17', 'number': '0-36'} if schema else []
    rec = {'document': {'doc_no': '0125567010086', 'tax_no': '0105557047106', 'buyer_tax_id': '0125567010086'}}
    verify(rec, page_, ('doc',), read=read, task='ถ้ามี เลขที่ เล่มที่ ให้ใส่ เล่มที่/เลขที่')
    assert rec['document']['doc_no'] == '17/0-36' and rec['document']['tax_no'] == '17/0-36' and asks[0][0] > 1000
    rec = {'document': {'doc_no': '0125567010086', 'tax_no': None}}
    verify(rec, page_, ('doc',), read=lambda b, w, bbox=None, schema=None: {'book_no': '17', 'number': '0-99'} if schema else [], task='เล่มที่')
    assert rec['document']['doc_no'] is None                       # 0-99 is not printed on the page: not accepted


def test_ar_code_fixed_when_the_seller_field_repeats_the_buyer_id():
    from app.v2_verify import verify
    page_ = _ds_page(); page_.width = 2550
    rec = {'document': {'buyer_tax_id': '0125567010086', 'ar_code': '0105557047106', '_seller_tax_id': '0125567010086'}}
    verify(rec, page_, ('tax',))
    assert rec['document']['ar_code'] == '0125567010086'
