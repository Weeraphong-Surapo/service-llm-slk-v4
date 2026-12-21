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


def _bm_page():
    return _vpage([('บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด', (200, 40, 800, 80), 0.95),
                   ('เลขประจำตัวผู้เสียภาษีอากร 0105550090936', (60, 200, 700, 230), 0.95),
                   ('นามผู้ซื้อบริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด', (60, 260, 600, 290), 0.9),
                   ('SOLDTO', (60, 292, 160, 310), 0.97),
                   ('สำนักงานใหญ่', (100, 320, 300, 350), 0.97),
                   ('เลขที่ 88/8 หมู่ที่ 12', (100, 360, 500, 390), 0.97),
                   ('0745539002982', (300, 450, 600, 480), 0.97)])


def test_buyer_name_branch_word_is_reread_from_the_name_line():
    asked = []
    def read(b, what, bbox=None, schema=None):
        asked.append(bbox); return {'name': 'บริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด'}
    rec = {'document': {'buyer_name': 'สำนักงานใหญ่', 'buyer_tax_id': '0745539002982'}}
    ch = verify(rec, _bm_page(), ('tax',), read=read)
    assert rec['document']['buyer_name'] == 'บริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด' and ch[-1]['reason'] == 'buyer_name_crop_reread'
    for wrong in ('บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด', 'สำนักงานใหญ่', 'เลขที่ 88/8 หมู่ที่ 12'):
        rec = {'document': {'buyer_name': 'สำนักงานใหญ่'}}
        verify(rec, _bm_page(), ('tax',), read=lambda b, w, bbox=None, schema=None, x=wrong: {'name': x})
        assert rec['document']['buyer_name'] is None   # a branch word is never a name: empty, as for unreadable


def test_good_buyer_name_is_not_reread():
    asked = []
    rec = {'document': {'buyer_name': 'บริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด'}}
    verify(rec, _bm_page(), ('tax',), read=lambda *a, **k: asked.append(1) or {'name': 'x'})
    assert not asked and rec['document']['buyer_name'] == 'บริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด'


def test_master_code_takes_the_tax_id_only_when_the_task_says_so():
    task = 'รหัสเจ้าหนี้ = ใช้เลขประจำตัวผู้เสียภาษีอากร 13 หลัก'
    rec = {'document': {'Code': 'IN126100004', 'Name1': 'S&D', 'TaxNo': '0105550090936'}}
    verify(rec, _bm_page(), ('tax',), task=task)
    assert rec['document']['Code'] == '0105550090936'
    rec = {'document': {'Code': 'V001', 'Name1': 'S&D', 'TaxNo': '0105550090936'}}
    verify(rec, _bm_page(), ('tax',), task='Code = รหัสภายใน')
    assert rec['document']['Code'] == 'V001'


def test_vendor_name_from_customer_box_is_replaced_by_the_issuer():
    task = 'อ่านเจ้าหนี้จากข้อมูลผู้ขาย'
    def read(b, what, bbox=None, schema=None):
        return {'name': 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด', 'address': '133 ถนนเชียงใหม่', 'telephone': '02-863-2217'}
    rec = {'document': {'Code': '0105550090936', 'Name1': 'บริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด', 'TaxNo': '0105550090936', 'Address': 'เลขที่ 88/8', 'Telephone': None}}
    verify(rec, _bm_page(), ('tax',), read=read, task=task)
    assert rec['document']['Name1'] == 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด' and rec['document']['Telephone'] == '02-863-2217'
    rec = {'document': {'Code': '0105550090936', 'Name1': 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด', 'TaxNo': '0105550090936'}}
    asked = []
    verify(rec, _bm_page(), ('tax',), read=lambda *a, **k: asked.append(1) or {}, task=task)
    assert not asked


def test_book_number_added_when_the_task_asks_for_it():
    rec = {'document': {'doc_no': '0-37', 'tax_no': '0-37'}}
    verify(rec, _ds_page(), ('doc',), task='ให้ส่ง "เล่มที่/เลขที่"')
    assert rec['document'] == {'doc_no': '17/0-37', 'tax_no': '17/0-37'}
    rec = {'document': {'doc_no': '0-37'}}
    verify(rec, _ds_page(), ('doc',), task='เลขที่เอกสาร')
    assert rec['document']['doc_no'] == '0-37'
    rec = {'document': {'doc_no': '17/0-37'}}
    verify(rec, _ds_page(), ('doc',), task='เล่มที่/เลขที่')
    assert rec['document']['doc_no'] == '17/0-37'


def test_vendor_tax_id_is_not_the_customer_box_id():
    pg = _vpage([('บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', (600, 40, 950, 70), 0.9),
                 ('เลขประจำตัวผู้เสียภาษีอากร 0105550090936', (600, 80, 950, 110), 0.9),
                 ('ชื่อลูกค้า NAME/ADDRESS บจก. พงษ์เจริญ', (40, 150, 500, 180), 0.9),
                 ('เลขประจำตัวผู้เสียภาษีอากร 0105530035778', (40, 260, 500, 290), 0.9)])
    rec = {'document': {'Code': '0105530035778', 'Name1': 'x', 'TaxNo': '0105530035778'}}
    verify(rec, pg, ('tax',), task='อ่านเจ้าหนี้ รหัสเจ้าหนี้ = ใช้เลขประจำตัวผู้เสียภาษีอากร 13 หลัก')
    assert rec['document']['TaxNo'] == '0105550090936' and rec['document']['Code'] == '0105550090936'


def test_book_number_value_printed_beside_the_label():
    pg = _vpage([('เล่มที่', (700, 100, 780, 130), 0.95), ('17', (850, 88, 880, 115), 0.95), ('เลขที่', (700, 150, 780, 180), 0.95),
                 ('0-37', (850, 140, 900, 168), 0.95)])
    rec = {'document': {'doc_no': '0-37', 'tax_no': '0-37'}}
    verify(rec, pg, ('doc',), task='เล่มที่/เลขที่')
    assert rec['document']['doc_no'] == '17/0-37'


def test_unclear_old_name_needs_a_better_page_match():
    rec = {'document': {'buyer_name': 'บริษัท สยามพิคซ์ จำกัด'}}
    verify(rec, _bm_page(), ('tax',), read=lambda *a, **k: {'name': 'บริษัท ไม่มี บนใบ จำกัด'})
    assert rec['document']['buyer_name'] == 'บริษัท สยามพิคซ์ จำกัด'


def test_vendor_tax_id_reread_when_only_the_customer_id_is_seen():
    pg = _vpage([('บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', (600, 40, 950, 70), 0.9),
                 ('ชื่อลูกค้า NAME/ADDRESS บจก. พงษ์เจริญ', (40, 150, 500, 180), 0.9),
                 ('เลขประจำตัวผู้เสียภาษีอากร 0105530035778', (40, 200, 500, 230), 0.9)])
    task = 'อ่านเจ้าหนี้ รหัสเจ้าหนี้ = ใช้เลขประจำตัวผู้เสียภาษีอากร 13 หลัก'
    rec = {'document': {'Code': '0105530035778', 'Name1': 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', 'TaxNo': '0105530035778'}}
    verify(rec, pg, ('tax',), read=lambda b, w, bbox=None, schema=None: {} if schema else ['0105530035778', '0105550090936'], task=task)
    assert rec['document']['TaxNo'] == '0105550090936' and rec['document']['Code'] == '0105550090936'
    rec = {'document': {'Code': '0105530035778', 'Name1': 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', 'TaxNo': '0105530035778'}}
    verify(rec, pg, ('tax',), read=lambda b, w, bbox=None, schema=None: {} if schema else ['0105550090935'], task=task)
    assert rec['document']['TaxNo'] == '0105530035778'


def test_free_rows_zeroed_only_when_the_item_sum_proves_it():
    pg = _vpage([('1 ขายซาก AS5912-0003 ผ้าใบไนล่อน 1 ชิ้น แถม แถม', (60, 400, 900, 430), 0.9),
                 ('2 ขายซาก OF50010 ผ้าใบไนล่อน 1 ชิ้น 37.38 37.38', (60, 440, 900, 470), 0.9),
                 ('3 ขายซาก TL57001 ชุดรอก 1 ชิ้น แถม แถม', (60, 480, 900, 510), 0.9)])
    items = lambda: [{'name': 'ขายซาก AS5912-0003 ผ้าใบ', 'price': '37.38', 'amount': '37.38'},
                     {'name': 'ขายซาก OF50010 ผ้าใบ', 'price': '37.38', 'amount': '37.38'},
                     {'name': 'ขายซาก TL57001 ชุดรอก', 'price': '93.46', 'amount': '93.46'}]
    rec = {'document': {'sum_of_item_amount': '37.38'}, 'items': items()}
    verify(rec, pg, ('amount',))
    assert [x['amount'] for x in rec['items']] == ['0.00', '37.38', '0.00'] and rec['items'][0]['price'] == '0.00'
    rec = {'document': {'sum_of_item_amount': '74.76'}, 'items': items()}   # zeroing does not balance: unchanged
    verify(rec, pg, ('amount',))
    assert [x['amount'] for x in rec['items']] == ['37.38', '37.38', '93.46']


def test_document_number_breaking_task_pattern_takes_ocr_or_crop():
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import fix_number_pattern
    task = 'เลขที่รูปแบบ IVB471xxxx เช่น IVB4711031'
    pg = _vpage([('เลขที่', (1500, 450, 1600, 520), 0.9), ('IVB4710025', (1600, 470, 1800, 540), 0.9)])
    rec = {'document': {'doc_no': 'IVB47110025', 'tax_no': 'IVB47110025'}}
    ch = []; fix_number_pattern(rec, pg, ch, None, task)
    assert rec['document'] == {'doc_no': 'IVB4710025', 'tax_no': 'IVB4710025'}
    pg = _vpage([('เลขที่', (1500, 450, 1600, 520), 0.9)])
    rec = {'document': {'doc_no': 'IVB47110020'}}
    ch = []; fix_number_pattern(rec, pg, ch, lambda b, w, bbox=None: ['IVB4710020'], task)
    assert rec['document']['doc_no'] == 'IVB4710020' and ch[0]['reason'] == 'document_number_task_pattern_crop'
    rec = {'document': {'doc_no': 'IVB47110020'}}
    fix_number_pattern(rec, pg, [], lambda b, w, bbox=None: ['IVB4719999'], task)   # not one digit away
    assert rec['document']['doc_no'] == 'IVB47110020'
    rec = {'document': {'doc_no': 'IVB4710020'}}
    fix_number_pattern(rec, pg, [], lambda b, w, bbox=None: 1 / 0, task)            # fits: never re-read
    fix_number_pattern(rec, pg, [], lambda b, w, bbox=None: 1 / 0, 'no pattern here')


def test_odd_year_fixed_only_from_page_evidence():
    import datetime
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import fix_odd_year
    be = datetime.date.today().year + 543
    pg = _vpage([('วันที่', (1500, 550, 1600, 610), 0.9)])
    rec = {'document': {'doc_date': '08/10/2589', 'due_date': '08/10/2589', 'other_date': '01/01/2589'}}
    ch = []; fix_odd_year(rec, pg, [], ch, lambda b, w, bbox=None: [f'08/10/{be}'])
    assert rec['document'] == {'doc_date': f'08/10/{be}', 'due_date': f'08/10/{be}', 'other_date': '01/01/2589'}
    assert ch[0]['reason'] == 'document_date_year_from_crop'
    rec = {'document': {'doc_date': '08/10/2589'}}
    fix_odd_year(rec, pg, [], [], lambda b, w, bbox=None: ['09/10/' + str(be)])     # other day: keep
    assert rec['document']['doc_date'] == '08/10/2589'
    rec = {'document': {'doc_date': f'08/10/{be}'}}
    fix_odd_year(rec, pg, [], [], lambda b, w, bbox=None: 1 / 0)                   # plausible: never re-read


def test_tax_id_copied_from_task_list_is_replaced_by_the_printed_one():
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import fix_tax_id_copied_from_task
    task = 'ลูกค้าประจำ เช่น บริษัท พงษ์จิตต์ จำกัด (0105516001101)'
    pg = _vpage([('0105535055271', (1640, 416, 1914, 477), 1.0)])
    rec = {'document': {'buyer_tax_id': '0105516001101'}}
    ch = []; fix_tax_id_copied_from_task(rec, pg, [], ch, task)
    assert rec['document']['buyer_tax_id'] == '0105535055271'
    rec = {'document': {'doc_no': 'IVB4710025', 'tax_no': '0105535055271', 'buyer_tax_id': '0105516001101'}}
    fix_tax_id_copied_from_task(rec, pg, [], [], task); assert rec['document']['buyer_tax_id'] == '0105535055271'
    rec = {'document': {'buyer_tax_id': '0105535055271'}}   # printed: kept
    fix_tax_id_copied_from_task(rec, pg, [], [], task); assert rec['document']['buyer_tax_id'] == '0105535055271'
    pg2 = _vpage([('0105516001101', (1640, 416, 1914, 477), 1.0)])
    rec = {'document': {'buyer_tax_id': '0105516001101'}}   # really this customer
    fix_tax_id_copied_from_task(rec, pg2, [], [], task); assert rec['document']['buyer_tax_id'] == '0105516001101'


def test_buyer_id_equal_to_issuer_corner_id_is_replaced_or_cleared():
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import verify
    lines = [('ชื่อลูกค้า', (40, 200, 160, 240), 0.9), ('0105535055271', (1530, 150, 1790, 200), 1.0),
             ('เลขประจำตัวผู้เสียภาษีอากร 0105516001101 สำนักงานใหญ่', (200, 500, 980, 540), 0.86),
             ('x', (10, 2700, 20, 2710), 0.9)]
    rec = {'document': {'buyer_tax_id': '0105535055271', 'ar_code': '0105535055271'}}
    verify(rec, _vpage(lines))
    assert rec['document']['buyer_tax_id'] == '0105516001101' and rec['document']['ar_code'] != '0105535055271'
    rec = {'document': {'buyer_tax_id': '0105535055271', 'ar_code': ''}}
    verify(rec, _vpage(lines[:2] + lines[3:]), read=lambda b, w, bbox=None, schema=None: [])
    assert rec['document']['buyer_tax_id'] is None
    rec = {'document': {'buyer_tax_id': '0105516001101'}}            # already the customer's: untouched
    verify(rec, _vpage(lines)); assert rec['document']['buyer_tax_id'] == '0105516001101'


def test_nested_buyer_name_is_reread_like_the_flat_key():
    # Web prompt shape: {"seller": {"name_th": ...}, "buyer": {"name": ..., "tax_id": ...}}
    read = lambda b, w, bbox=None, schema=None: {'name': 'บริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด'}
    for wrong in ('สำนักงานใหญ่', 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด'):
        rec = {'seller': {'name_th': 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด', 'tax_id': '0105550090936'},
               'buyer': {'name': wrong, 'tax_id': '0745539002982'}}
        ch = verify(rec, _bm_page(), ('tax',), read=read)
        assert rec['buyer']['name'] == 'บริษัท สยามฟู้ดส์อินดัสทรี่ จำกัด' and ch[-1]['field'] == 'buyer.name'
        assert rec['seller']['name_th'] == 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด'   # the seller's name is never touched
    rec = {'buyer': {'name': 'สำนักงานใหญ่'}}
    verify(rec, _bm_page(), ('tax',), read=lambda b, w, bbox=None, schema=None: {'name': None})
    assert rec['buyer']['name'] is None


def test_label_number_glyphs_and_dates():
    from app.v2_verify import _digit_glyphs, DATE_LIKE
    assert _digit_glyphs('IVB471001S') == 'IVB4710015' and _digit_glyphs('IVB4710015') == 'IVB4710015' and _digit_glyphs('SO1234') == 'SO1234'
    assert DATE_LIKE.match('21/10256') and not DATE_LIKE.match('IVB4710021')


def test_issuer_name_as_buyer_is_cleared_when_not_reread():
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import fix_buyer_name
    pg = _vpage([('บริษัท พงษ์เจริญศิลป์ บรรจุภัณฑ์ จำกัด', (200, 40, 800, 90), 0.9), ('ชื่อลูกค้า', (40, 300, 160, 340), 0.9),
                 ('x', (10, 2700, 20, 2710), 0.9)])
    rec = {'document': {'buyer_name': 'บริษัท พงษ์เจริญสิลป์ บรรจุภัณฑ์ จำกัด'}}
    ch = []; fix_buyer_name(rec, pg, [], ch, lambda *a, **k: {'name': None})
    assert rec['document']['buyer_name'] is None
    rec = {'document': {'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด'}}
    fix_buyer_name(rec, pg, [], [], lambda *a, **k: {'name': None}); assert rec['document']['buyer_name'] == 'บริษัท พงษ์จิตต์ จำกัด'


def test_issuer_with_ocr_noise_in_company_word():
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import fix_buyer_name
    pg = _vpage([('บธิษัท พงษ์เจริญศิลป์ บรรจุภัณฑ์ จำกัด', (330, 68, 1300, 150), 0.9), ('PONGCHAROENSLIP INTERPACK CO.LTD.', (334, 145, 1287, 206), 0.9),
                 ('ซื่อลูกค้า', (55, 378, 180, 437), 0.9), ('บริษท พงษ์ธิตศ์ จำกัด', (212, 395, 543, 464), 0.8), ('x', (10, 2800, 20, 2810), 0.9)])
    rec = {'document': {'buyer_name': 'บริษัท พงษ์เจริญศิลป์ บรรจุภัณฑ์ จำกัด'}}
    fix_buyer_name(rec, pg, [], [], lambda *a, **k: {'name': 'บริษัท พงษ์จิตต์ จำกัด'})
    assert rec['document']['buyer_name'] == 'บริษัท พงษ์จิตต์ จำกัด'


def test_quantity_from_amount_only_when_printed():
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import fix_line_quantity
    rec = {'document': {'sum_of_item_amount': '7506.00', 'tax_amount': '525.42', 'before_tax_amount': '7506.00'},
           'items': [{'quantity': '1', 'price': '18.00', 'amount': '7506.00'}]}
    ch = []; fix_line_quantity(rec, _vpage([('417', (600, 500, 640, 530), 0.8)]), ch)
    assert rec['items'][0]['quantity'] == '417' and ch[0]['reason'] == 'quantity_is_amount_over_price_ocr'
    rec['items'][0]['quantity'] = '1'
    fix_line_quantity(rec, _vpage([('7,506.00', (800, 500, 900, 530), 0.8)]), [])
    assert rec['items'][0]['quantity'] == '1'


def test_empty_buyer_id_reread_from_customer_box():
    from test_v2_validate_exceptions import _vpage
    from app.v2_verify import reread_empty_buyer_id
    pg = _vpage([('ชื่อลูกค้า', (40, 200, 160, 240), 0.9), ('0105535055271', (770, 150, 900, 200), 1.0), ('x', (10, 1390, 20, 1395), 0.9)])
    rec = {'document': {'buyer_tax_id': None}}
    reread_empty_buyer_id(rec, pg, [], [], lambda *a, **k: {'tax_id': '0125560015830'})
    assert rec['document']['buyer_tax_id'] == '0125560015830'
    for bad in ('0105535055271', '0125560015831'):           # issuer's id, bad check digit
        rec = {'document': {'buyer_tax_id': None}}
        reread_empty_buyer_id(rec, pg, [], [], lambda *a, b=bad, **k: {'tax_id': b}); assert rec['document']['buyer_tax_id'] is None


def _bad_buyer_page(buyer_line):
    return _vpage([('เลขประจำตัวผู้เสียภาษีอากร0105550090936 สาขาที่ออกใบกำกับภาษี/Branch : สำนักงานใหญ่', (100, 400, 1490, 520), 0.95),
                   ('นามผู้ซื้อ บริษัท มัลติเพลส คอร์ปอเรชั่น จำกัด', (100, 600, 900, 650), 0.95),
                   (buyer_line, (110, 920, 924, 980), 0.95)])


def test_buyer_id_failing_check_digit_is_repaired_from_ocr_and_ar_code_follows():
    # OCR sees the id through a scan line (a space in it); the VLM misread 5 as 3.
    rec = {'document': {'buyer_tax_id': '0105533028271', 'ar_code': '0105533028271', '_seller_tax_id': '0105550090936'}}
    ch = verify(rec, _bad_buyer_page('เลขประจำตัวผู้เสียภาษีอากร0105553028 271'), ('tax',))
    assert rec['document']['buyer_tax_id'] == '0105553028271' and rec['document']['ar_code'] == '0105553028271'
    assert ch


def test_buyer_id_with_two_valid_neighbours_needs_the_crop_reread():
    rec = {'document': {'buyer_tax_id': '0105546891044', 'ar_code': '0105546891044', '_seller_tax_id': '0105550090936'}}
    page = _bad_buyer_page('เลขประจำตัวผู้เสียภาษีอากร0105546 (21044')
    verify(rec, page, ('tax',))
    assert rec['document']['buyer_tax_id'] == '0105546891044'  # no re-read: two valid ids tie, left for the user
    verify(rec, page, ('tax',), read=lambda b, what, **k: ['0105546091044'])
    assert rec['document']['buyer_tax_id'] == '0105546091044' and rec['document']['ar_code'] == '0105546091044'
    ok = {'document': {'buyer_tax_id': '0105553028271', '_seller_tax_id': '0105550090936'}}
    assert verify(ok, _bad_buyer_page('เลขประจำตัวผู้เสียภาษีอากร0105553028271'), ('tax',)) == []


def _faded_copy_page():
    return _vpage([('เลขประจำตัวผู้เสียภาษีอากร', (1626, 343, 1900, 380), 0.9),
                   ('0105535055271', (1670, 444, 1900, 480), 0.9),
                   ('ซื่อลูกค้า', (57, 408, 200, 440), 0.9),
                   ('IVB4711028', (1699, 562, 1900, 600), 0.9),
                   ('เสงประจตำนู้เสียกาซืกากร 010ร537129565 สำนัตงานใหญ่', (223, 685, 1300, 720), 0.8)])


def test_buyer_id_from_ocr_when_the_vlm_left_seller_and_buyer_ids_empty():
    # The seller's id is filled from OCR first, then the buyer's (printed lower, glyph 5 read as ร).
    rec = {'document': {'doc_no': 'IVB4711028', 'buyer_tax_id': None, '_seller_tax_id': None}}
    verify(rec, _faded_copy_page(), ('tax',))
    assert rec['document']['_seller_tax_id'] == '0105535055271' and rec['document']['buyer_tax_id'] == '0105537129565'


def test_buyer_address_that_is_the_tax_id_line_is_cleared():
    rec = {'document': {'buyer_tax_id': '0105557056423', 'buyer_address': 'เลขที่ 0105557056423 สำนักงานใหญ่'}}
    ch = verify(rec, _faded_copy_page(), ('tax',))
    assert rec['document']['buyer_address'] is None and any(c['reason'] == 'buyer_address_was_tax_id_line_cleared' for c in ch)
    ok = {'document': {'buyer_tax_id': '0105557056423', 'buyer_address': '9 ซ.เทียนทะเล 26 แขวงท่าข้าม กรุงเทพฯ 10150'}}
    verify(ok, _faded_copy_page(), ('tax',)); assert ok['document']['buyer_address'].startswith('9 ซ.')


def test_zero_padded_twelve_digit_run_does_not_fill_the_buyer_id():
    # 140105357056 is a faded 12-digit run; with a 0 in front it passes the check digit by chance. It must not become the buyer's id.
    page = _vpage([('เลขประจำตัวผู้เสียภาษีอากร', (1626, 343, 1900, 380), 0.9),
                   ('0105535055271', (1670, 444, 1900, 480), 0.9),
                   ('แประจาค้าล้ดิอจานือ14 140105357056 สานักงานในญ่', (220, 657, 1300, 700), 0.8)])
    rec = {'document': {'buyer_tax_id': None, '_seller_tax_id': None}}
    verify(rec, page, ('tax',))
    assert rec['document']['buyer_tax_id'] is None and rec['document']['_seller_tax_id'] == '0105535055271'


def test_buyer_id_the_vlm_put_in_the_seller_slot_moves_when_ocr_reads_it_only_through_a_repair():
    rec = {'document': {'doc_no': 'IVB4711028', 'buyer_tax_id': None, '_seller_tax_id': '0105537129565'}}
    verify(rec, _faded_copy_page(), ('tax',))
    assert rec['document']['buyer_tax_id'] == '0105537129565' and rec['document']['_seller_tax_id'] == '0105535055271'
