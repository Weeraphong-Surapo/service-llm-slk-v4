from test_v2_validate_exceptions import _vpage

from app.v2_verify import verify


def _ds_page():
    return _vpage([('บริษัท ดีเอส ไทย พาณิชย์ จำกัด', (100, 80, 500, 110), 0.95),
                   ('เล่มที่ 17', (700, 90, 900, 120), 0.95),
                   ('เลขที่ 0-37', (700, 140, 900, 170), 0.95),
                   ('เลขประจำตัวผู้เสียภาษี', (700, 260, 950, 290), 0.95),
                   ('0105557047106', (750, 300, 950, 330), 0.95),
                   ('เลขประจำตัวผู้เสียภาษี 0105567244559', (100, 300, 600, 330), 0.95),
                   ('ได้รับเงินจาก บริษัท พีบี พลาสติก จำกัด', (100, 340, 600, 370), 0.95),
                   ('รวมราคาทั้งสิ้น 30,800.00', (600, 1000, 950, 1030), 0.95),
                   ('จำนวนภาษีมูลค่าเพิ่ม 2,156.00', (600, 1040, 950, 1070), 0.95),
                   ('จำนวนเงินทั้งสิ้น 32,956.00', (600, 1080, 950, 1110), 0.95)])


def test_before_tax_is_total_minus_vat_when_items_and_rate_prove_it():
    doc = {'sum_of_item_amount': '20,020.00', 'discount_amount': '0', 'before_tax_amount': '14,010.00',
           'except_tax_amount': '1,401.40', 'tax_amount': '1,401.40', 'tax_rate': '7', 'total_amount': '21,421.40'}
    rec = {'document': dict(doc)}
    ch = verify(rec, _ds_page(), ('amount',))
    assert rec['document']['before_tax_amount'] == '20,020.00' and rec['document']['except_tax_amount'] == '0.00'
    assert [c['reason'] for c in ch] == ['before_tax_from_total_minus_vat', 'exempt_amount_no_room_in_total']


def test_before_tax_left_alone_when_consistent_or_unproven():
    ok = {'sum_of_item_amount': '30,800.00', 'before_tax_amount': '30,800.00', 'except_tax_amount': '0',
          'tax_amount': '2,156.00', 'total_amount': '32,956.00'}
    rec = {'document': dict(ok)}
    assert verify(rec, _ds_page(), ('amount',)) == [] and rec['document'] == ok
    # Exempt items: before + VAT + exempt = total already holds.
    mixed = {'sum_of_item_amount': '1,500.00', 'before_tax_amount': '1,000.00', 'except_tax_amount': '500.00',
             'tax_amount': '70.00', 'total_amount': '1,570.00'}
    rec = {'document': dict(mixed)}
    assert verify(rec, _ds_page(), ('amount',)) == [] and rec['document'] == mixed
    # VAT is not 7% of total - VAT: no proof, no change.
    odd = {'sum_of_item_amount': '1,000.00', 'before_tax_amount': '900.00', 'tax_amount': '50.00', 'total_amount': '1,050.00'}
    rec = {'document': dict(odd)}
    assert verify(rec, _ds_page(), ('amount',)) == [] and rec['document'] == odd
    # Neither the item sum nor the page shows total - VAT.
    unproven = {'before_tax_amount': '900.00', 'tax_amount': '70.00', 'total_amount': '1,070.00'}
    rec = {'document': dict(unproven)}
    assert verify(rec, _ds_page(), ('amount',)) == [] and rec['document'] == unproven


def test_before_tax_rule_ignores_summaries_without_a_before_tax_field():
    rec = {'summary': {'total_amount': 7000.0, 'discount': 0, 'vat_amount': 490.0, 'grand_total': 7280.0}}
    before = dict(rec['summary'])
    verify(rec, _ds_page(), ('amount',))
    assert rec['summary'] == before


def test_tax_id_separators_removed_for_13_digits_only():
    rec = {'document': {'buyer_tax_id': '3 1018 00812 46 2', 'ar_code': '3-1018-00812-46-2', 'doc_no': 'IV690229'},
           'seller': {'tax_id': '0105 550 090 936'}, 'buyer': {'tax_id': '12 34'}}
    ch = verify(rec, _vpage([('x', (0, 0, 10, 10), 0.9)]), ('tax',))
    assert rec['document']['buyer_tax_id'] == '3101800812462' and rec['document']['ar_code'] == '3101800812462'
    assert rec['seller']['tax_id'] == '0105550090936' and rec['buyer']['tax_id'] == '12 34'
    assert rec['document']['doc_no'] == 'IV690229'
    assert {c['reason'] for c in ch} == {'tax_id_separators_removed'}


def test_document_number_near_a_tax_id_is_cleared_and_reread():
    pg = _ds_page()
    asked = []

    def read(block, what, bbox=None, schema=None):
        asked.append(bbox)
        return {'book_no': '17', 'number': '0-37'}
    rec = {'document_number': '010557047106', 'seller': {'tax_id': '0105557047106'}, 'buyer': {'tax_id': '0105567244559'}}
    ch = verify(rec, pg, ('doc',), read=read)
    assert rec['document_number'] == '0-37' and len(asked) == 1
    assert [c['reason'] for c in ch][:2] == ['number_field_was_tax_id', 'document_number_crop_reread_after_tax_id']


def test_empty_document_number_is_reread_only_when_printed_on_the_page():
    pg = _ds_page()
    rec = {'document_number': None}
    ch = verify(rec, pg, ('doc',), read=lambda b, w, bbox=None, schema=None: {'book_no': '17', 'number': '0-37'})
    assert rec['document_number'] == '0-37' and ch[-1]['reason'] == 'document_number_crop_reread_empty'
    rec = {'document_number': None}
    verify(rec, pg, ('doc',), read=lambda b, w, bbox=None, schema=None: {'book_no': None, 'number': 'INV-999'})
    assert rec['document_number'] is None
    # The 2.13 form joins book and number when the task asks for เล่มที่.
    rec = {'document': {'doc_no': None}}
    verify(rec, pg, ('doc',), read=lambda b, w, bbox=None, schema=None: {'book_no': '17', 'number': '0-37'}, task='doc_no "เล่มที่/เลขที่"')
    assert rec['document']['doc_no'] == '17/0-37'


def test_long_document_number_far_from_any_tax_id_is_kept():
    rec = {'document_number': '202610000123', 'seller': {'tax_id': '0105557047106'}}
    verify(rec, _ds_page(), ('doc',))
    assert rec['document_number'] == '202610000123'


def test_taxno_in_a_master_record_is_the_tax_id_and_is_kept():
    pg = _ds_page()
    rec = {'document': {'Code': '0105557047106', 'Name1': 'บริษัท ดีเอส ไทย พาณิชย์ จำกัด', 'TaxNo': '0105557047106'}}
    verify(rec, pg, ('doc',))
    assert rec['document']['TaxNo'] == '0105557047106'
    # Beside a document number, tax_no is the tax-invoice number and a tax id there is still cleared.
    rec = {'document': {'doc_no': '17/0-37', 'tax_no': '0105557047106'}}
    verify(rec, pg, ('doc',))
    assert rec['document']['tax_no'] == '17/0-37'
