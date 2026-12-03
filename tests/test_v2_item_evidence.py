from app import invoice_v2 as v


def table(*rows):
    return '<table>' + ''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows) + '</table>'


def recover(html, *items, **totals):
    from app.v2_item_evidence import recover_item_evidence
    return recover_item_evidence(html, items, **totals)


def test_recovers_printed_columns_in_their_own_order_with_source_cells():
    header = ('#', 'รายละเอียด', 'ราคาต่อหน่วย', 'จำนวน', 'ยอดรวม')
    cells = ('2', 'บริการ<br/>ซ่อมท่อ', '125.50', '3', '376.50')
    row, = recover(table(header, cells))
    line = v.Line.model_validate(row.line)
    assert (line.description, line.quantity, line.unit_price, line.amount) == ('บริการ ซ่อมท่อ', 3, 125.50, 376.50)
    assert (row.headers, row.cells) == (header, ('2', 'บริการ ซ่อมท่อ', '125.50', '3', '376.50'))
    assert line.vat_basis == 'unknown' and line.printed_line_vat is None


def test_summary_ends_item_table_and_insurance_breakdown_is_not_priced_inventory():
    header = ('Description', 'Qty', 'Unit Price', 'Amount')
    data = table(header, ('Pump seal', '2', '11', '22'), ('Subtotal', '', '', '22'), ('VAT 7%', '', '', '1.54'), ('Paid by card', '', '', '23.54'))
    assert [r.line['description'] for r in recover(data)] == ['Pump seal']
    insurance = table(('รายละเอียด', 'จำนวนเงิน'), ('เบี้ยประกันภัย', '720'), ('อากรแสตมป์', '4'), ('อุปกรณ์เพิ่มพิเศษ', '2100'))
    assert recover(insurance) == []


def test_real_malformed_fuel_header_colspan_identifies_price_before_quantity():
    html = '<tr><th colspan="2">ราคาขายปลีกต่อหน่วย<td>จำนวน</td><td>จำนวนเงิน</td></th></tr><tr><td>HI DIESEL S</td><td>34.99</td><td>57.159</td><td>2,000.00</td></tr>'
    line = v.Line.model_validate(recover(html)[0].line)
    assert (line.quantity, line.unit_price, line.amount) == (57.159, 34.99, 2000)
    assert not recover(html.replace('colspan="2"', 'colspan="4"'))


def test_conflicting_arithmetic_never_repairs_digits_from_a_total():
    header = ('Description', 'Qty', 'Unit price', 'Amount')
    row, = recover(table(header, ('Gasket', '13', '20', '250.00')), subtotal_net=250, vat_amount=5, total_amount=255)
    assert row.line['quantity'] is row.line['unit_price'] is None
    # Explicit amount cell independently agrees with reconciled document subtotal.
    assert row.line['amount'] == 250 and 'row_arithmetic_conflict' in row.warnings
    row, = recover(table(header, ('Gasket', '13', '20', '250.00')))
    assert row.line['amount'] is None


def test_inline_fuel_with_quantity_and_currency_per_litre_needs_no_invented_header():
    for cells in [('Hi Diesel 18.217L,42.10B/L', '766.94'), ('Hi Diesel 18.217L,42.10฿/L 766.94',)]:
        row, = recover(table(cells))
        line = v.Line.model_validate(row.line)
        assert (line.description, line.quantity, line.unit_price, line.amount) == ('Hi Diesel', 18.217, 42.1, 766.94)
        assert row.cells == cells
    assert not recover(table(('Total volume 18.217L,42.10B/L 766.94',)))


def test_disagreement_between_structurer_and_typed_cells_is_field_local_and_never_swapped():
    text = table(('Description', 'Qty', 'Unit price', 'Amount'), ('Hİ Diesel S', '21.775', '36.74', '800.00'))
    candidate = dict(description='HI  DIESEL S', quantity=36.74, unit_price=21.775, amount=800)
    row, = recover(text, candidate)
    assert row.line['quantity'] is row.line['unit_price'] is None
    assert row.line['amount'] == 800 and 'quantity:reader_conflict' in row.warnings
    row, = recover(text, dict(candidate, quantity=None, unit_price=None, amount=802))
    assert row.line['amount'] is None and 'amount:reader_conflict' in row.warnings


def test_verified_document_totals_cross_check_sum_without_distributing_money():
    html = table(('Description', 'Quantity', 'Unit price', 'Amount'), ('Lamp', '3', '12', '36'), ('Seal', '2', '4', '8'))
    rows = recover(html, subtotal_net=45, vat_amount=3.15, total_amount=48.15)
    assert all(r.line['amount'] is None and 'item_document_total_conflict' in r.warnings for r in rows)
    rows = recover(html, subtotal_net=44, vat_amount=3.08, total_amount=47.08)
    assert all(r.line['vat_basis'] == 'exclusive' and r.line['vat_rate'] is None for r in rows)


def test_one_cell_service_row_under_combined_header_preserves_only_description():
    html = '<tr><td>#<br>รายละเอียด</td><td>จำนวน</td><td>ราคาต่อหน่วย</td><td>ยอดรวม</td></tr><tr><td colspan="4">1 ค่าบริการ รถเครน 25 ตัน<br>วันที่ 12/7/69 (ครึ่งวัน)</td></tr><tr><td>รวมเป็นเงิน</td><td>7,000.00 บาท</td></tr>'
    row, = recover(html, {'description': 'ค่าบริการ', 'amount': 7000}, subtotal_net=7000)
    assert row.line['description'] == 'ค่าบริการ รถเครน 25 ตัน วันที่ 12/7/69 (ครึ่งวัน)'
    assert row.line['amount'] is row.line['quantity'] is row.line['unit_price'] is None


def test_thermal_numeric_cell_overflow_does_not_shift_the_column_identities():
    header = '<tr><td colspan="2">ราคาขายปลีกต่อหน่วย</td><td>จำนวน</td><td>จำนวนเงิน</td></tr>'
    body = '<tr><td>Hİ DIESEL S</td><td></td><td>34.99</td><td>57,159 2,000.00</td></tr>'
    row, = recover(header + body, dict(description='HI DIESEL S', quantity=57159, unit_price=34.99, amount=2000), subtotal_net=1869.16, vat_amount=130.84, total_amount=2000)
    assert row.line['quantity'] is None
    assert v.Line.model_validate(row.line).unit_price == 34.99
    assert row.line['amount'] == 2000 and row.cells[-1] == '57,159 2,000.00'


def test_repeated_crop_table_merges_source_rows_and_abstains_on_conflicting_cells():
    h = ('Description', 'Qty', 'Unit price', 'Amount')
    page = table(h, ('Rubber seal', '2', '4', '8'), ('Copper tube', '4', '5', '20'))
    repeated = table(h, ('Rubber seal', '2', '4', '8'), ('Copper tube', '2', '10', '20'))
    rows = recover(page + repeated)
    assert len(rows) == 2 and rows[0].line['quantity'] == 2
    assert rows[1].line['quantity'] is rows[1].line['unit_price'] is None
    assert rows[1].line['amount'] == 20 and 'quantity:crop_conflict' in rows[1].warnings
    assert ('Copper tube', '2', '10', '20') in [cells for _, cells in rows[1].sources]
    incomplete = table(h, ('Rubber seal', '', '', '8'))
    row, = recover(incomplete + table(h, ('Rubber seal', '2', '4', '8')))
    assert row.line['quantity'] == 2 and row.line['unit_price'] == 4


def test_retail_typo_still_requires_complete_pump_header_and_fuel_identity():
    head = '<tr><td colspan="2">ราคายาปลีกต่อหน่วย</td><td>จำนวน</td><td>จำนวนเงิน</td></tr>'
    body = '<tr><td>HI DIESEL S</td><td>36.74</td><td>21.775</td><td>800.00</td></tr>'
    row, = recover(head + body)
    assert v.Line.model_validate(row.line).unit_price == 36.74
    assert not recover(head + body.replace('HI DIESEL S', 'Machine reference'))


def test_inline_litre_comma_only_when_unit_position_and_product_prove_its_scale():
    line = v.Line.model_validate(recover(table(('Hi Diesel 27,218L,36.740/L', '1,000.00')))[0].line)
    assert (line.quantity, line.unit_price, line.amount) == (27.218, 36.74, 1000)


def test_single_priced_row_reconciles_labeled_vat_rate_without_copying_summary_vat():
    h = table(('Description', 'Qty', 'Unit price', 'Amount'), ('Bearing', '1', '107', '107'))
    totals = dict(subtotal_net=100, vat_amount=7, total_amount=107)
    row, = recover(h + table(('VAT 7%', '7.00')), **totals)
    assert (row.line['vat_basis'], row.line['vat_rate'], row.line['printed_line_vat']) == ('inclusive', 7, None)
    assert recover(h + table(('Discount 7%', '7.00')), **totals)[0].line['vat_rate'] is None
    assert recover(h + table(('VAT 8%', '7.00')), **totals)[0].line['vat_rate'] is None


def test_merged_thermal_data_cell_uses_only_header_order_not_product_for_identity():
    header = ('รหัสสินค้า', 'รายการสินค้า', 'ราคาต่อหน่วย', 'จำนวน', 'ราคารวมเงิน')
    merged = '<tr><td colspan="5">HI DIESEL S 36.74 21.775 800.00</td></tr>'
    row, = recover(table(header).replace('</table>', merged + '</table>'))
    line = v.Line.model_validate(row.line)
    assert (line.description, line.quantity, line.unit_price, line.amount) == ('HI DIESEL S', 21.775, 36.74, 800)


def test_reader_conflict_must_not_hide_independent_row_arithmetic_failure():
    h = table(('Description', 'Qty', 'Unit price', 'Amount'), ('Box', '3', '100', '40'))
    row, = recover(h, dict(description='Box', quantity=4, unit_price=100, amount=40))
    assert row.line['quantity'] is row.line['unit_price'] is row.line['amount'] is None


def test_three_column_pump_header_and_merged_trailing_pair_preserve_amount_and_price():
    html = table(('ราคายาขายปลีกต่อหน่วย', 'จำนวน', 'จำนวนเงิน'), ('Hİ DIESEL S', '36.74', '27,218 1,000.00'))
    row, = recover(html, dict(description='HI DIESEL S', quantity=27218))
    line = v.Line.model_validate(row.line)
    assert (line.unit_price, line.quantity, line.amount) == (36.74, None, 1000)


def test_partial_service_description_and_its_crop_do_not_become_two_items_for_one_minor_ocr_typo():
    header = '<tr><td># รายละเอียด</td><td>จำนวน</td><td>ราคาต่อหน่วย</td><td>ยอดรวม</td></tr>'
    page = '<table>' + header + '<tr><td colspan="4">1 ค่าบริการรถเครน 40 ตัน วันที่ 3/8/69 (ครึ่งวัน)</td></tr></table>'
    crop = table(('#', 'รายละเอียด', 'จำนวน', 'ราคาต่อหน่วย', 'ยอดรวม'), ('1','ค่าบริการรถเครน 40 ถัน วันที่ 3/8/69 (ครึ่งวัน)', '1', '9000', '9000'))
    row, = recover(page + crop, dict(description='ค่าบริการรถเครน 40 ตัน วันที่ 3/8/69 (ครึ่งวัน)'))
    assert row.line['amount'] == 9000 and row.line['description'] == 'ค่าบริการรถเครน 40 ตัน วันที่ 3/8/69 (ครึ่งวัน)'
    assert len(row.sources) == 2
    assert len(recover(page + crop.replace('40 ถัน', '42 ถัน'))) != 1


def test_damaged_inline_fuel_units_preserve_only_separate_printed_amount_before_footer():
    item = 'HIDIESEL S 28,3/9L,34,9%B/L'
    summary = 'มูลค่าสินค้า : 934.56<br/>ภาษีมูลค่าเพิ่ม7%: 65.42<br/>รวมเป็นเงิน: 1,000.00'
    row, = recover(table((item + '<br/>1,000.00<br/>' + summary,)))
    assert row.line['description'] == 'HIDIESEL S' and row.line['amount'] == 1000
    assert row.line['quantity'] is row.line['unit_price'] is None
    assert not any(r.line['amount'] for r in recover(table((item + '<br/>' + summary,))))


def test_merged_columns_and_a_footer_label_with_punctuation_are_not_items():
    header = '<tr><td>Description</td><td colspan="2">Qty</td><td>Amount</td></tr>'
    row = '<tr><td>Part</td><td>9</td><td>400</td></tr>'
    assert recover(header + row) == []
    valid = table(('Description', 'Qty', 'Unit price', 'Amount'), ('TOTAL:', '1', '50', '50'))
    assert recover(valid) == []
    h = '<tr><td>Description</td><td>Qty</td><td>Unit price</td><td>Amount</td></tr>'
    assert not recover(h + '<tr><td rowspan="2">Seal</td><td>3</td><td>4</td><td>12</td></tr>')


def test_duplicate_line_names_in_full_table_are_not_tripled_by_an_ambiguous_crop():
    h = ('Description', 'Qty', 'Unit price', 'Amount')
    full = table(h, ('Cable', '3', '2', '6'), ('Cable', '4', '2', '8'))
    rows = recover(full + table(h, ('Cable', '5', '2', '10')))
    assert len(rows) == 2
    assert all(r.line['amount'] is None and 'crop_row_ambiguous' in r.warnings for r in rows)


def test_labeled_vat_rate_can_be_in_adjacent_cell_but_never_next_row():
    line = table(('Description', 'Qty', 'Unit price', 'Amount'), ('Tape', '1', '106', '106'))
    totals = dict(subtotal_net=100, vat_amount=6, total_amount=106)
    assert recover(line + table(('ภาษีมูลค่าเพิ่ม', '6.00%', '', '6.00')), **totals)[0].line['vat_rate'] == 6
    assert recover(line + table(('ภาษีมูลค่าเพิ่ม',), ('6.00%', 'discount')), **totals)[0].line['vat_rate'] is None


def test_disjoint_crop_identity_cannot_add_or_confirm_an_unobserved_item_for_single_candidate():
    h = ('Description', 'Qty', 'Unit price', 'Amount')
    rows = recover(table(h, ('Flux', '2', '10', '20')) + table(h, ('Cable', '2', '10', '20')), {'description': 'Flux'})
    assert not any(r.line['amount'] is not None for r in rows)
    assert any('crop_identity_conflict' in r.warnings for r in rows)


def test_vehicle_policy_context_does_not_turn_sum_insured_or_an_asset_table_into_items():
    policy = table(('กรมธรรม์ประกันภัยเลขที่', 'AB123'), ('ชื่อและที่อยู่ผู้เอาประกันภัย', 'A Co'))
    asset = table(('Description', 'Amount'), ('Diesel truck AX4', '850000'))
    assert recover(policy + asset, {'description': 'Diesel truck AX4', 'amount': 850000}) == []
