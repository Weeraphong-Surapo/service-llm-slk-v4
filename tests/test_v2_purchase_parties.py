import sqlite3

from app import v2_ocr as O
from app import v2_registry as R
from app.v2_output_shape import object_shape
from app.v2_verify import HIDDEN_BUYER, add_hidden_buyer, ocr_tax_ids, strip_hidden, verify, group_rows

OWN, SELLER, SELLER2 = '0105535055271', '0105530035778', '0105556020301'


def _page(lines, width=1000, height=1400):
    return O.OCRPage(1, width, height, 300, b'', [O.OCRBlock(f'b{i}', t, bb, 0.9, 'paddleocr') for i, (t, bb) in enumerate(lines, 1)])


def _rec(seller_id, ap=None):
    return {'document': {'seller_tax_id': seller_id, 'ap_code': ap, 'seller_name': 'S&D', 'doc_no': 'IN1'}}


S_AND_D = [('เลขประจำตัวผู้เสียภาษี' + SELLER, (100, 100, 600, 130)),
           ('ชื่อลูกค้า', (100, 300, 300, 330)),
           ('TAX ID : ' + OWN, (100, 340, 500, 370))]


def test_seller_id_that_is_the_companys_own_id_becomes_the_other_id_on_the_page():
    rec = _rec(OWN, ap=OWN)
    ch = verify(rec, _page(S_AND_D), ('tax',), own_ids={OWN})
    assert rec['document']['seller_tax_id'] == SELLER and rec['document']['ap_code'] == SELLER
    assert {c['reason'] for c in ch} >= {'seller_tax_id_was_own_id'}


def test_a_creditor_code_that_is_not_the_wrong_id_is_left_alone():
    rec = _rec(OWN, ap='CBPR01')
    verify(rec, _page(S_AND_D), ('tax',), own_ids={OWN})
    assert rec['document']['seller_tax_id'] == SELLER and rec['document']['ap_code'] == 'CBPR01'


def test_creditor_code_holding_the_own_id_takes_the_sellers_id_when_the_seller_id_is_right():
    rec = _rec(SELLER, ap=OWN)
    ch = verify(rec, _page(S_AND_D), ('tax',), own_ids={OWN})
    assert rec['document']['seller_tax_id'] == SELLER and rec['document']['ap_code'] == SELLER
    assert [c['reason'] for c in ch] == ['creditor_code_was_own_id']


def test_empty_creditor_code_defaults_to_the_sellers_id_but_a_printed_code_stays():
    rec = _rec(SELLER, ap=None)
    ch = verify(rec, _page(S_AND_D), ('tax',), own_ids={OWN})
    assert rec['document']['ap_code'] == SELLER and [c['reason'] for c in ch] == ['creditor_code_defaults_to_seller_tax_id']
    rec = _rec(SELLER, ap='CBPR01')
    assert verify(rec, _page(S_AND_D), ('tax',), own_ids={OWN}) == [] and rec['document']['ap_code'] == 'CBPR01'


def test_no_other_id_readable_empties_the_field_instead_of_keeping_the_own_id():
    rec = _rec(OWN, ap=OWN)
    page = _page([('TAX ID : ' + OWN, (100, 340, 500, 370))])
    ch = verify(rec, page, ('tax',), own_ids={OWN})
    assert rec['document']['seller_tax_id'] is None and rec['document']['ap_code'] is None
    assert ch[0]['reason'] == 'seller_tax_id_was_own_id_seller_unreadable'


def test_a_real_seller_id_and_unknown_own_ids_are_untouched():
    rec = _rec(SELLER, ap=SELLER)
    assert verify(rec, _page(S_AND_D), ('tax',), own_ids={OWN}) == [] and rec['document']['seller_tax_id'] == SELLER
    rec = _rec(OWN)
    verify(rec, _page(S_AND_D), ('tax',), own_ids=set())
    assert rec['document']['seller_tax_id'] == OWN


def test_two_other_ids_are_ambiguous_and_nothing_is_changed():
    page = _page(S_AND_D + [('เลขประจำตัวผู้เสียภาษี ' + SELLER2, (100, 500, 600, 530))])
    rec = _rec(OWN)
    verify(rec, page, ('tax',), own_ids={OWN})
    assert rec['document']['seller_tax_id'] == OWN


def test_look_alike_glyphs_in_a_tax_id_are_repaired_only_when_the_check_digit_passes():
    page = _page([('เลขประจำตัวผู้เสียภาษีอากร 0105ร56020301', (100, 100, 700, 130))])
    assert [(d, k) for d, _, k in ocr_tax_ids(page, group_rows(page.blocks))] == [(SELLER2, 'repaired')]
    bad = _page([('เลขประจำตัวผู้เสียภาษีอากร 0105ร56020302', (100, 100, 700, 130))])
    assert ocr_tax_ids(bad, group_rows(bad.blocks)) == []
    no_label = _page([('รหัส 0105ร56020301', (100, 100, 700, 130))])
    assert ocr_tax_ids(no_label, group_rows(no_label.blocks)) == []


def _schema():
    s = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    return object_shape({'document': object_shape({'doc_no': s, 'seller_tax_id': s, 'seller_name': s})})


def test_hidden_buyer_slots_are_added_next_to_a_seller_only_schema_and_stripped_again():
    task, schema, holder = add_hidden_buyer('TASK', _schema())
    props = schema['properties']['document']['properties']
    assert holder == ('document',) and all(k in props for k in HIDDEN_BUYER) and task.endswith('TASK') and 'REFERENCE NO.' in task
    rec = {'document': {'doc_no': 'A', 'seller_tax_id': SELLER, **{k: 'x' for k in HIDDEN_BUYER}}}
    strip_hidden(rec, holder)
    assert rec == {'document': {'doc_no': 'A', 'seller_tax_id': SELLER}}


def test_no_hidden_buyer_when_the_schema_already_has_a_buyer_id_or_no_seller_id():
    s = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    both = object_shape({'document': object_shape({'seller_tax_id': s, 'buyer_tax_id': s})})
    buyer_only = object_shape({'document': object_shape({'buyer_tax_id': s})})
    for sch in (both, buyer_only):
        assert add_hidden_buyer('T', sch) == ('T', sch, None)


def test_own_issuers_is_a_clear_leader_only(tmp_path, monkeypatch):
    db = tmp_path / 'customers.sqlite'
    monkeypatch.setenv('V2_REGISTRY_DB', str(db))
    c = R._db(str(db))
    with c:
        for i in range(25):
            c.execute('INSERT INTO numbers VALUES (?,?,?,?,?)', ('cl', OWN, f'IVB{i}', 1, 0))
        c.execute('INSERT INTO numbers VALUES (?,?,?,?,?)', ('cl', SELLER, 'IN1', 4, 0))
    c.close()
    assert R.own_issuers('cl') == {OWN}
    assert R.own_issuers('other-client') == set()
    c = R._db(str(db))
    with c:
        c.execute('INSERT INTO numbers VALUES (?,?,?,?,?)', ('cl', SELLER, 'IN2', 20, 0))
    c.close()
    assert R.own_issuers('cl') == set()


def test_creditor_code_that_is_the_own_id_with_a_lost_digit_follows_the_seller_id():
    rec = _rec(SELLER, ap='010553505271')
    verify(rec, _page(S_AND_D), ('tax',), own_ids={OWN})
    assert rec['document']['ap_code'] == SELLER


# --- seller party block and customer code -------------------------------------------------------------------------
SCGP_PAGE = [('SCGP', (111, 62, 538, 213)),
             ('บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', (2199, 116, 2707, 167)),
             ('1 ถนนปูนซิเมนต์ไทย แขวงบางซื่อ', (2199, 165, 2506, 202)),
             ('เขตบางซื่อ กรุงเทพมหานคร 10800', (2194, 200, 2504, 245)),
             ('โทร. 02-586-5555 แฟกซ์ 02-586-1421', (2197, 279, 2589, 324)),
             ('เลขประจำตัวผู้เสียภาษีอากร ' + SELLER2, (2195, 319, 2683, 363)),
             ('ชื่อลูกค้า NAME/ADDRESS', (149, 213, 725, 285)),
             ('บจก. พงษ์เจริญศิลป์บรรจุภัณฑ์', (427, 218, 921, 286)),
             ('205 ซอยท่าข้าม 8', (429, 275, 712, 328)),
             ('เลขประจำตัวผู้เสียภาษีอากร ' + OWN, (152, 499, 645, 550)),
             ('รหัสลูกค้า1003274', (148, 536, 458, 590))]


def _scgp(name='SCGP', addr='205 ซอยท่าข้าม 8 แขวงแสนสุข เขตบางขุนเทียน กรุงเทพฯ 10150', ap=None, buyer_addr=''):
    return {'document': {'seller_tax_id': SELLER2, 'ap_code': ap, 'seller_name': name, 'seller_address': addr, '_buyer_address': buyer_addr}}


def _reader(answer, asked):
    def read(block, what, bbox=None, schema=None):
        asked.append(bbox)
        return answer
    return read


def test_a_logo_as_seller_name_is_replaced_by_the_confirmed_crop_reading():
    rec, asked = _scgp(), []
    verify(rec, _page(SCGP_PAGE, 3484, 2464), ('tax',), read=_reader({'name': 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', 'address': '1 ถนนปูนซิเมนต์ไทย แขวงบางซื่อ เขตบางซื่อ กรุงเทพมหานคร 10800'}, asked), own_ids={OWN})
    d = rec['document']
    assert d['seller_name'] == 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด' and d['seller_address'].startswith('1 ถนนปูนซิเมนต์ไทย') and len(asked) == 1


def test_an_unconfirmed_crop_name_falls_back_to_the_blocks_company_line_and_leaves_the_address():
    rec = _scgp()
    verify(rec, _page(SCGP_PAGE, 3484, 2464), ('tax',), read=_reader({'name': 'บริษัท แสวงหาผลิตภัณฑ์ จำกัด', 'address': 'ที่อยู่มั่ว 99'}, []), own_ids={OWN})
    assert rec['document']['seller_name'] == 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด' and rec['document']['seller_address'].startswith('205 ซอยท่าข้าม')


def _sd_page():
    return _page([('บริษัท เอสแอนด์ดี อินดัสทรี้จำกัด', (359, 39, 1306, 132)), ('S&D INDUSTRIESCO. LTD.', (372, 134, 1300, 193)),
                  ('สำนักงานใหญ่ : 56 ซอยบางกระดี16 แขวงแสมดำเขตบางขุนเทียน กรุงทพๆ 10150', (383, 215, 1568, 259)),
                  ('เลขประจำตัวผู้เสียภาษี' + SELLER, (385, 314, 936, 360)), ('TAX ID : ' + OWN, (159, 543, 588, 587))], 2508, 3516)


def _sd_rec():
    return {'document': {'seller_tax_id': SELLER, 'ap_code': SELLER, 'seller_name': 'S&D INDUSTRIES CO., LTD.',
                         'seller_address': '56 ซอยบางกระดาน 16 แขวงบางนาใต้ เขตบางนา กรุงเทพฯ 10150'}}


def test_a_name_that_matches_a_line_of_the_block_is_kept_and_the_address_follows_the_confirmed_crop():
    rec, asked = _sd_rec(), []
    verify(rec, _sd_page(), ('tax',), read=_reader({'name': 'บริษัท เอสแอนด์ดี อินดัสทรี้ จำกัด', 'address': '56 ซอยบางกระดี่ 16 แขวงแสมดำ เขตบางขุนเทียน กรุงเทพฯ 10150'}, asked), own_ids={OWN})
    assert rec['document']['seller_name'] == 'S&D INDUSTRIES CO., LTD.' and 'แสมดำ' in rec['document']['seller_address'] and len(asked) == 1


def test_a_crop_address_that_disagrees_with_the_ocr_text_of_the_block_is_not_used():
    rec = _sd_rec()
    before = dict(rec['document'])
    verify(rec, _sd_page(), ('tax',), read=_reader({'name': 'x', 'address': '999 ถนนอื่น เขตอื่น จังหวัดอื่น 99999'}, []), own_ids={OWN})
    assert rec['document'] == before


def test_no_company_line_above_the_id_means_no_change():
    page = _page([('เลขประจำตัวผู้เสียภาษี' + SELLER, (385, 314, 936, 360))], 2508, 3516)
    rec = {'document': {'seller_tax_id': SELLER, 'ap_code': SELLER, 'seller_name': 'SCGP', 'seller_address': 'x'}}
    asked = []
    verify(rec, page, ('tax',), read=_reader({'name': 'n'}, asked), own_ids={OWN})
    assert rec['document']['seller_name'] == 'SCGP' and asked == []


def test_creditor_code_printed_as_the_customer_code_becomes_the_sellers_id_but_a_real_code_stays():
    rec = _scgp(name='บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', addr=None, ap='1003274')
    verify(rec, _page(SCGP_PAGE, 3484, 2464), ('tax',), own_ids={OWN})
    assert rec['document']['ap_code'] == SELLER2
    rec = _scgp(name='บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', addr=None, ap='CBPR01')
    verify(rec, _page(SCGP_PAGE + [('CBPR01', (900, 900, 1000, 940))], 3484, 2464), ('tax',), own_ids={OWN})
    assert rec['document']['ap_code'] == 'CBPR01'
