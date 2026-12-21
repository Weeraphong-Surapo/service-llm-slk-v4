from app.v2_enforce import HIDDEN_ITEM, add_hidden_item, enforce
from app.v2_output_shape import object_shape

TASK = 'ปี พ.ศ. ในบิล แปลงเป็น ค.ศ. (ลบ 543) ... ตัดจุลภาคคั่นหลักพัน ... DueDate = DocDate + CreditDay'


def doc(**k):
    d = {'doc_date': '04/09/2569', 'credit_day': '30 Days', 'due_date': '04/12/2569', 'tax_rate': '7.00%',
         'before_tax_amount': '485.96', 'tax_amount': '34.02', 'total_amount': '519.98'}
    d.update(k)
    return d


def test_days_rate_dates_and_separators_follow_the_task():
    rec = {'document': doc(before_tax_amount='30,000.00', tax_amount='2,100.00', total_amount='32,100.00')}
    enforce(rec, TASK)
    d = rec['document']
    assert d['credit_day'] == '30' and d['tax_rate'] == '7'
    assert d['doc_date'] == '04/09/2026' and d['due_date'] == '04/10/2026'
    assert d['before_tax_amount'] == '30000.00' and d['total_amount'] == '32100.00'


def test_no_conversion_or_comma_removal_unless_the_task_asks():
    rec = {'document': doc(before_tax_amount='30,000.00', credit_day='7')}
    enforce(rec, 'วันที่เก็บตามที่ปรากฏ ไม่แปลง พ.ศ./ค.ศ.')
    d = rec['document']
    assert d['doc_date'] == '04/09/2569' and d['due_date'] == '11/09/2569' and d['before_tax_amount'] == '30,000.00'


def test_cash_and_unparsable_credit_leave_due_date():
    rec = {'document': doc(credit_day='0', due_date='04/09/2569')}
    assert not [c for c in enforce(rec, '') if 'due' in c['reason']]
    rec = {'document': doc(credit_day=None, due_date=None)}
    enforce(rec, '')
    assert rec['document']['due_date'] is None


def test_line_vat_rounds_per_line_and_adds_up_to_the_printed_vat():
    lines = [{'before_tax_amount': b, 'tax_amount': '0', 'net_amount': '0'} for b in ('0.00', '37.38', '37.38', '18.69', '93.46')]
    rec = {'document': doc(before_tax_amount='186.91', tax_amount='13.08', total_amount='199.99'), 'items': lines}
    enforce(rec, '')
    taxes = [x['tax_amount'] for x in rec['items']]
    assert taxes[0] == '0.00' and taxes[1] == '2.62'
    assert round(sum(float(t) for t in taxes), 2) == 13.08
    assert all(abs(float(x['net_amount']) - float(x['before_tax_amount']) - float(x['tax_amount'])) < 1e-9 for x in rec['items'])


def test_line_vat_skipped_when_lines_and_vat_disagree():
    lines = [{'before_tax_amount': '1000.00', 'tax_amount': '70.00', 'net_amount': '1070.00'}]
    rec = {'document': doc(before_tax_amount='2000.00', tax_amount='140.00'), 'items': lines}
    enforce(rec, '')
    assert rec['items'][0] == {'before_tax_amount': '1000.00', 'tax_amount': '70.00', 'net_amount': '1070.00'}


def _bare(amount, discount=None):
    return {'name': 'x', 'amount': amount, 'discount_amount': discount, 'before_tax_amount': None, 'tax_amount': None, 'net_amount': None}


def test_line_amounts_follow_when_the_lines_came_without_before_tax():
    rec = {'document': doc(before_tax_amount='36959.50', tax_amount='2587.17', total_amount='39546.67'),
           'items': [_bare(a) for a in ('3120.00', '2772.00', '8749.50', '10584.00', '4066.00', '7668.00')]}
    enforce(rec, '')
    items = rec['items']
    assert [x['before_tax_amount'] for x in items] == ['3120.00', '2772.00', '8749.50', '10584.00', '4066.00', '7668.00']
    assert round(sum(float(x['tax_amount']) for x in items), 2) == 2587.17
    assert round(sum(float(x['net_amount']) for x in items), 2) == 39546.67
    assert all(abs(float(x['net_amount']) - float(x['before_tax_amount']) - float(x['tax_amount'])) < 1e-9 for x in items)


def test_line_before_tax_less_the_line_discount():
    rec = {'document': doc(before_tax_amount='900.00', tax_amount='63.00', total_amount='963.00'), 'items': [_bare('1000.00', '100.00')]}
    enforce(rec, '')
    assert rec['items'][0] == {'name': 'x', 'amount': '1000.00', 'discount_amount': '100.00', 'before_tax_amount': '900.00', 'tax_amount': '63.00', 'net_amount': '963.00'}


def test_no_line_base_is_made_up_when_lines_do_not_add_up_to_the_header():
    for header, lines in (('2000.00', [_bare('1000.00')]),                        # lines short of the printed before-tax
                          ('1000.00', [_bare('600.00'), _bare(None)]),            # a line without an amount
                          ('1000.00', [_bare('600.00'), _bare('beaucoup')])):     # an unreadable amount
        rec = {'document': doc(before_tax_amount=header, tax_amount='70.00'), 'items': lines}
        enforce(rec, '')
        assert all(x['before_tax_amount'] is None and x['tax_amount'] is None and x['net_amount'] is None for x in rec['items'])


def test_read_line_amounts_are_kept_and_only_the_missing_ones_filled():
    lines = [{'name': 'a', 'amount': '600.00', 'discount_amount': None, 'before_tax_amount': '600.00', 'tax_amount': None, 'net_amount': None}, _bare('400.00')]
    rec = {'document': doc(before_tax_amount='1000.00', tax_amount='70.00', total_amount='1070.00'), 'items': lines}
    enforce(rec, '')
    assert [x['before_tax_amount'] for x in rec['items']] == ['600.00', '400.00'] and rec['items'][1]['net_amount'] == '428.00'


def test_hidden_item_description_fills_only_empty_names():
    s = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    schema = object_shape({'document': object_shape({'doc_no': s}),
                           'items': {'type': 'array', 'items': object_shape({'code': s, 'name': s, 'amount': s})}})
    task, new, key = add_hidden_item('task', schema)
    assert key == 'items' and HIDDEN_ITEM in new['properties']['items']['items']['properties'] and task.endswith('task')
    assert HIDDEN_ITEM not in schema['properties']['items']['items']['properties']
    rec = {'items': [{'name': None, 'amount': '1', HIDDEN_ITEM: 'งานขนย้าย  เครื่องจักร'}, {'name': 'X', 'amount': '2', HIDDEN_ITEM: 'Y'}]}
    ch = enforce(rec, '', key)
    assert rec['items'] == [{'name': 'งานขนย้าย เครื่องจักร', 'amount': '1'}, {'name': 'X', 'amount': '2'}]
    assert ch[0]['reason'] == 'item_name_from_printed_description'


def test_hidden_item_not_added_when_items_have_a_description():
    s = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    schema = object_shape({'items': {'type': 'array', 'items': object_shape({'description': s, 'amount': s})}})
    assert add_hidden_item('t', schema) == ('t', schema, None)


def test_item_text_takes_task_spelling_for_look_alike_letters():
    from app.v2_enforce import enforce
    task = 'รายการ ขายซาก/ขายสินค้า = สินค้า'
    rec = {'items': [{'name': 'ขายชาก AS5912-0003 ผ้าใบ', 'amount': '0.00'}, {'name': 'ชายซาก OF50010'}, {'name': 'ขายสินค้า ชาม'}]}
    ch = enforce(rec, task)
    assert [i['name'] for i in rec['items']] == ['ขายซาก AS5912-0003 ผ้าใบ', 'ขายซาก OF50010', 'ขายสินค้า ชาม']
    assert {c['reason'] for c in ch} == {'spelling_from_task_term'}


def test_task_spelling_leaves_header_and_words_the_task_uses():
    from app.v2_enforce import enforce
    task = 'ขายซาก และ ขายชาม'
    rec = {'document': {'name': 'ขายชาก'}, 'items': [{'name': 'ขายชาม'}, {'name': 'ขายชาก'}]}
    enforce(rec, task)
    assert rec['document']['name'] == 'ขายชาก' and rec['items'][0]['name'] == 'ขายชาม' and rec['items'][1]['name'] == 'ขายซาก'


def test_debtor_code_and_listed_customer_name():
    from app.v2_enforce import enforce
    task = 'ArCode = เลขภาษีผู้ซื้อ\nลูกค้าประจำ เช่น บริษัท นำง่ายฮง จำกัด (0105557056423), บริษัท พงษ์จิตต์ จำกัด (0105516001101)'
    rec = {'document': {'buyer_tax_id': '0105557056423', 'ar_code': '', 'buyer_name': '', 'total_amount': '1.003.66'}}
    enforce(rec, task)
    assert rec['document'] == {'buyer_tax_id': '0105557056423', 'ar_code': '0105557056423', 'buyer_name': 'บริษัท นำง่ายฮง จำกัด', 'total_amount': '1,003.66'}


def test_debtor_leaves_bad_checksum_unlisted_and_read_names():
    from app.v2_enforce import enforce
    task = 'ArCode = เลขภาษีผู้ซื้อ บริษัท นำง่ายฮง จำกัด (0105557056423)'
    bad = {'document': {'buyer_tax_id': '0105557056424', 'ar_code': '', 'buyer_name': ''}}
    read = {'document': {'buyer_tax_id': '0105557056423', 'ar_code': 'X1', 'buyer_name': 'บริษัท อื่น จำกัด'}}
    enforce(bad, task); enforce(read, task)
    assert bad['document']['ar_code'] == '' and bad['document']['buyer_name'] == ''
    assert read['document'] == {'buyer_tax_id': '0105557056423', 'ar_code': 'X1', 'buyer_name': 'บริษัท อื่น จำกัด'}
    no_rule = {'document': {'buyer_tax_id': '0105557056423', 'ar_code': ''}}
    enforce(no_rule, 'อ่านใบกำกับ'); assert no_rule['document']['ar_code'] == ''


def test_money_marks():
    from app.v2_enforce import enforce
    rec = {'document': {'subtotal': '113,26699', 'total_amount': '7,169.-', 'paid_amount': '1.234.567', 'tax_amount': '1,003.66', 'tax_rate': '7.000'}}
    enforce(rec, 'x')
    assert rec['document'] == {'subtotal': '113,266.99', 'total_amount': '7,169.00', 'paid_amount': '1,234,567.00', 'tax_amount': '1,003.66', 'tax_rate': '7'}


def test_sanity_clears_impossible_values_only():
    from app.v2_enforce import enforce
    rec = {'document': {'doc_no': 'SR-1', 'tax_no': '0105535055271', 'doc_date': '270', 'tax_date': '18/02/2026',
                        'tax_amount': '296285.59', 'total_amount': '296285.59'}}
    enforce(rec, 'ส่งวันที่ตามที่พิมพ์ ให้แอปแปลงปี ลบ 543')
    assert rec['document'] == {'doc_no': 'SR-1', 'tax_no': None, 'doc_date': None, 'tax_date': '18/02/2026', 'tax_amount': None, 'total_amount': '296285.59'}
    ok = {'document': {'doc_no': 'R1', 'tax_no': 'R1', 'doc_date': '06/02/69', 'tax_amount': '0', 'total_amount': '10.00'}}
    enforce(ok, 'ให้แอปแปลงปี ลบ 543'); assert ok['document']['doc_date'] == '06/02/69' and ok['document']['tax_amount'] == '0'
    master = {'TaxNo': '0105535055271'}
    enforce(master, ''); assert master['TaxNo'] == '0105535055271'


def test_line_arithmetic_quantity_dots_and_one_bad_amount():
    from app.v2_enforce import enforce
    rec = {'document': {'sum_of_item_amount': '136206.00', 'before_tax_amount': '136206.00', 'tax_amount': '9534.42'},
           'items': [{'quantity': '4.729', 'price': '14.00', 'amount': '66206.00'}, {'quantity': '5.000', 'price': '14.00', 'amount': '70000.00'},
                     {'quantity': '2.500', 'price': '100.00', 'amount': '250.00'}]}
    rec['document']['sum_of_item_amount'] = '136456.00'
    enforce(rec, 'x')
    assert [i['quantity'] for i in rec['items']] == ['4729', '5000', '2.500']   # a real decimal quantity stays
    rec = {'document': {'sum_of_item_amount': '16315.30', 'before_tax_amount': '16315.30', 'tax_amount': '1'},
           'items': [{'quantity': '251', 'price': '14.20', 'amount': '3564.20'}, {'quantity': '219', 'price': '18.70', 'amount': '4093.30', 'before_tax_amount': '4093.30'},
                     {'quantity': '1', 'price': '8655.80', 'amount': '8655.80'}]}
    ch = enforce(rec, 'x')
    assert rec['items'][1]['amount'] == '4095.30' and rec['items'][1]['before_tax_amount'] == '4095.30'
    assert 'line_amount_is_quantity_times_price' in {c['reason'] for c in ch}


def test_line_arithmetic_leaves_unproven_rows():
    from app.v2_enforce import enforce
    two_bad = {'document': {'sum_of_item_amount': '300.00', 'before_tax_amount': '300.00', 'tax_amount': '1'},
               'items': [{'quantity': '1', 'price': '10.00', 'amount': '100.00'}, {'quantity': '1', 'price': '10.00', 'amount': '200.00'}]}
    enforce(two_bad, 'x'); assert [i['amount'] for i in two_bad['items']] == ['100.00', '200.00']
    no_fit = {'document': {'sum_of_item_amount': '999.00', 'before_tax_amount': '999.00', 'tax_amount': '1'},
              'items': [{'quantity': '219', 'price': '18.70', 'amount': '4093.30'}]}
    enforce(no_fit, 'x'); assert no_fit['items'][0]['amount'] == '4093.30'


def test_tax_no_follows_doc_no_when_task_says_so():
    from app.v2_enforce import enforce
    task = '- TaxNo/TaxDate: ไม่มีเครดิต (เงินสด)+หรือเป็นใบ TAX Invoice ใส่ = DocNo/DocDate; มีเครดิต เว้นว่างทั้งคู่'
    rec = {'document': {'doc_no': 'IVB4710002', 'doc_date': '01/10/2569', 'tax_no': None, 'tax_date': '01/10/2569'}}
    ch = enforce(rec, task)
    assert rec['document']['tax_no'] == 'IVB4710002' and 'tax_invoice_number_is_document_number_by_task' in {c['reason'] for c in ch}
    credit = {'document': {'doc_no': 'IVB4710003', 'doc_date': '01/10/2569', 'tax_no': None, 'tax_date': None}}
    enforce(credit, task); assert credit['document']['tax_no'] is None        # credit sale left empty on purpose
    other = {'document': {'doc_no': 'IVB4710002', 'doc_date': '01/10/2569', 'tax_no': None, 'tax_date': '01/10/2569'}}
    enforce(other, 'อ่านใบกำกับ'); assert other['document']['tax_no'] is None   # no such rule in the task


def test_debtor_repairs_ar_code_with_a_lost_digit():
    from app.v2_enforce import enforce
    task = 'ArCode = เลขภาษีผู้ซื้อ'
    rec = {'document': {'buyer_tax_id': '0107537000891', 'ar_code': '017537000891'}}
    enforce(rec, task)
    assert rec['document']['ar_code'] == '0107537000891'
    other = {'document': {'buyer_tax_id': '0107537000891', 'ar_code': 'C-0042'}}
    enforce(other, task)
    assert other['document']['ar_code'] == 'C-0042'
    far = {'document': {'buyer_tax_id': '0107537000891', 'ar_code': '0105557056423'}}
    enforce(far, task)
    assert far['document']['ar_code'] == '0105557056423'


def test_item_warehouse_and_shelf_fixed_by_the_task_only_when_empty():
    from app.v2_enforce import enforce
    task = '- DepartCode ว่าง; WHCode = ShelfCode = "000/สำนักงานใหญ่"\nArCode = เลขภาษีผู้ซื้อ'
    rec = {'document': {'doc_no': 'IV1'}, 'items': [{'code': None, 'wh_code': None, 'shelf_code': ''},
                                                      {'code': None, 'wh_code': '001/คลังอื่น', 'shelf_code': None}]}
    enforce(rec, task)
    assert rec['items'][0]['wh_code'] == rec['items'][0]['shelf_code'] == '000/สำนักงานใหญ่'
    assert rec['items'][1]['wh_code'] == '001/คลังอื่น' and rec['items'][1]['shelf_code'] == '000/สำนักงานใหญ่'
    assert rec['items'][0]['code'] is None and 'wh_code' not in rec['document']
    plain = {'items': [{'wh_code': None, 'shelf_code': None}]}
    enforce(plain, 'อ่านใบกำกับ'); assert plain['items'][0] == {'wh_code': None, 'shelf_code': None}
