from app.v2_output_shape import requested_shape


TEXT = '''<div>BLUE BIRD CO., LTD.</div><table><tr><td>นามผู้ซื้อ คุณสมใจ SOLD TO</td></tr>
<tr><td>เลขที่ AX-00019 NO.</td></tr><tr><td>วันที่ DATE 03/11/2568</td></tr>
<tr><td>TERMS OF PAYMENT</td><td>30 days</td></tr></table>
<table><tr><td>ลำดับ NO.</td><td>รายการ DESCRIPTION</td><td>จำนวน QUANTITY</td><td>ราคาต่อหน่วย UNIT PRICE</td><td>จำนวนเงิน AMOUNT</td></tr>
<tr><td>1</td><td>Widget</td><td>2 ชิ้น</td><td>15.00</td><td>30.00</td></tr></table>
TOTAL AMOUNT 30.00\nDISCOUNT 0.00\nAFTER DISCOUNT 30.00\nVAT 5.00% 1.50\nGRAND TOTAL 31.50'''


def words(line, y=30):
    return [(10+i*40, y, 45+i*40, y+10, s) for i, s in enumerate(line.split())]


SPATIAL = (words('TAX INVOICE COPY') + words('SOLD TO', 100) + words('DESCRIPTION QUANTITY AMOUNT', 220), 600, 800)


def extract(fields, text=TEXT, spatial=SPATIAL):
    from app.v2_fast_invoice import fast_invoice
    props = requested_shape('Requested JSON structure: {' + fields + '}')[1]['properties']
    return fast_invoice(props, text, spatial)


def test_projects_requested_identifiers_and_reconciled_totals_only():
    fields = '"document_number":string|null,"issue_date":string|null,"summary":{"grand_total":number|null,"after_discount":number|null,"vat_amount":number|null}'
    assert extract(fields) == ({'document_number':'AX-00019', 'issue_date':'03/11/2568', 'summary':{'grand_total':31.50, 'after_discount':30.0, 'vat_amount':1.5}}, {})
    assert extract(fields, TEXT.replace('31.50','33.00')) is None
    assert extract(fields, spatial=([], 1, 1)) is None


def test_rich_projection_abstains_by_leaf_instead_of_guessing():
    fields = ('"po_number":string|null,"customer":{"name":string|null},'
              '"signatures":{"collector_cashier":string|null},"payment":{"methods_checked":string[]},'
              '"summary":{"amount_in_words":string|null}')
    record, missing = extract(fields, TEXT + '\nCollector/Cashier: Signature of Approver')
    assert record == {'po_number':None, 'customer':{'name':None}, 'signatures':{'collector_cashier':None},
                      'payment':{'methods_checked':[]}, 'summary':{'amount_in_words':None}}
    assert missing == {'po_number':'header', 'customer.name':'header', 'signatures.collector_cashier':'footer',
                       'payment.methods_checked':'footer', 'summary.amount_in_words':'footer'}


def test_unsupported_shapes_do_not_consume_an_invoice_request():
    for field in ('"unknown":string|null', '"summary":{"grand_total":string|null}',
                  '"seller":string|null', '"customer":{"id":number|null}', '"issue_date":string'):
        assert extract(field) is None


def test_summary_uses_printed_footer_values_and_abstains_on_conflicts():
    fields = '"summary":{"total_amount":number|null,"discount":number|null,"vat_rate_percent":number|null}'
    assert extract(fields) == ({'summary':{'total_amount':30.0, 'discount':0.0, 'vat_rate_percent':5.0}}, {})
    record, missing = extract(fields, TEXT.replace('DISCOUNT 0.00','DISCOUNT 1.00'))
    assert record['summary'] == {'total_amount':None, 'discount':None, 'vat_rate_percent':5.0}
    assert set(missing) == {'summary.discount', 'summary.total_amount'}
    assert extract(fields, TEXT.replace('5.00%','6.00%'))[0]['summary']['vat_rate_percent'] is None
    assert extract(fields, TEXT + '\nGRAND TOTAL 130.00') is None
    assert extract(fields, TEXT.replace('31.50','31.5000')) is None


def test_reads_title_status_and_parties_from_their_own_header_regions():
    fields = ('"document_type":string|null,"copy_status":string|null,"payment_terms":string|null,'
              '"seller":{"name_en":string|null},"customer":{"name":string|null}')
    header = words('BLUE BIRD CO., LTD.', 55) + words('คุณสมใจ',110)
    spatial = (SPATIAL[0]+header, 600, 800)
    record, missing = extract(fields, spatial=spatial)
    assert record == {'document_type':'TAX INVOICE', 'copy_status':'COPY', 'payment_terms':'30 days',
                      'seller':{'name_en':'BLUE BIRD CO., LTD.'}, 'customer':{'name':'คุณสมใจ'}}
    assert missing == {}
    # Product or footer words cannot corroborate a person's name or a copy marking.
    shifted = [w for w in SPATIAL[0] if w[4]!='COPY'] + words('COPY คุณสมใจ',700)
    assert extract(fields, spatial=(shifted,600,800))[0]['copy_status'] is None
    assert extract(fields, spatial=(shifted,600,800))[0]['customer']['name'] is None


def test_header_label_must_have_an_unambiguous_value_in_its_own_row():
    fields = '"po_number":string|null,"seller":{"phone":string|null},"payment_terms":string|null'
    header = '<tr><td>เลขที่ใบสั่งซื้อ P/O NO.</td><td>00097-P</td></tr><tr><td>โทร./Tel : 02-111-3333</td></tr>'
    text = TEXT.replace('<tr><td>นามผู้ซื้อ', header + '<tr><td>นามผู้ซื้อ')
    assert extract(fields,text)[0] == {'po_number':'00097-P','seller':{'phone':'02-111-3333'},'payment_terms':'30 days'}
    text = text.replace('00097-P','').replace('30 days','........') + '\nP/O NO. 00097-P'
    assert extract(fields,text)[1] == {'po_number':'header','payment_terms':'header'}


def test_agreeing_role_scoped_address_and_branch_are_literal():
    fields = '"seller":{"address_en":string|null,"address_th":string|null,"branch":string|null},"customer":{"address":string|null}'
    header = '<tr><td>สำนักงานใหญ่ : ถนนราชา 12345 Head Office : 15 River Road</td></tr><tr><td>Branch :</td><td>00139</td></tr>'
    text = TEXT.replace('<tr><td>นามผู้ซื้อ',header+'<tr><td>นามผู้ซื้อ').replace('SOLD TO</td></tr>','SOLD TO</td></tr><tr><td>ที่อยู่ ADDRESS 15 Palm Street</td></tr>')
    spatial = (SPATIAL[0]+words('ถนนราชา 12345 15 River Road 00139',75)+words('15 Palm Street',160),600,800)
    record, missing = extract(fields,text,spatial)
    assert record == {'seller':{'address_en':'15 River Road','address_th':'ถนนราชา 12345','branch':'00139'}, 'customer':{'address':'15 Palm Street'}}
    assert missing == {}
    assert extract(fields,text.replace('15 Palm Street','15 Plum Street'),spatial)[0]['customer']['address'] is None


def test_incomplete_party_name_and_placeholder_id_remain_unresolved():
    fields = '"customer":{"name":string|null},"document_number":string|null'
    spatial = (SPATIAL[0]+words('คุณสมใจดี',110),600,800)
    assert extract(fields,TEXT.replace('AX-00019','---'),spatial)[0] == {'customer':{'name':None},'document_number':None}


def test_missing_spatial_and_unhandled_item_layout_fall_back():
    assert extract('"document_number":string|null', spatial=None) is None
    assert extract('"items":string,"document_number":string|null') is None
    assert extract('"items":[{"serial":string}],"document_number":string|null') is None


def test_real_request_shape_projects_metadata_without_touching_item_schema():
    from pathlib import Path
    from app.v2_fast_invoice import fast_invoice
    from app.v2_output_shape import checked, object_shape
    samples = Path(__file__).resolve().parents[1]/'samples'
    if not all((samples/name).is_file() for name in ('request-nested-01.txt','iv690229-transcript.html')):
        import pytest
        pytest.skip('local accounting replay fixtures not installed')
    props = requested_shape((samples/'request-nested-01.txt').read_text())[1]['properties']
    record, missing = fast_invoice(props, (samples/'iv690229-transcript.html').read_text(), SPATIAL)
    assert checked(object_shape({k:v for k,v in props.items() if k!='items'}), record) is record
    assert 'items' in props and 'items' not in record
    assert record['seller']['tax_id'] is None and missing['seller.tax_id'] == 'header'
    assert record['customer']['tax_id'] and record['seller']['tax_id'] != record['customer']['tax_id']
    assert record['signatures']['collector_cashier'] is None and missing['signatures.collector_cashier'] == 'footer'


def test_amount_in_words_comes_from_a_printed_label_and_matching_footer_not_a_total():
    fields = '"summary":{"amount_in_words":string|null}'
    phrase = 'Thirty one baht fifty satang'
    text = TEXT + '\nAmount in words: ' + phrase
    assert extract(fields,text,(SPATIAL[0]+words(phrase,620),600,800)) == ({'summary':{'amount_in_words':phrase}}, {})
    assert extract(fields,text,(SPATIAL[0]+words(phrase,115),600,800))[1] == {'summary.amount_in_words':'footer'}


def test_buyer_tax_id_is_not_taken_from_an_unrelated_note():
    fields = '"customer":{"tax_id":string|null}'
    note = '<tr><td>Seller contact note: เลขประจำตัวผู้เสียภาษีอากร</td><td>1234567890121</td></tr>'
    text = TEXT.replace('<tr><td>เลขที่ AX',note+'<tr><td>เลขที่ AX')
    assert extract(fields,text) == ({'customer':{'tax_id':None}}, {'customer.tax_id':'header'})
