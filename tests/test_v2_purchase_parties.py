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
