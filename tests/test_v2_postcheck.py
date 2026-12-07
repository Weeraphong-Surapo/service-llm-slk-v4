import copy
from app.v2_postcheck import check
from app.v2_output_shape import requested_shape, checked


def page(**kw):
    p={'document_number':'IV1','seller':{'tax_id':'0105554032248'},'buyer':{'tax_id':'0105550090936'},
       'items':[{'description':'HI DIESEL S','quantity':57.159,'unit_price':34.99,'amount':2000.0}],
       'summary':{'total_amount':2000.0,'discount':0,'vat_amount':130.84,'grand_total':2000.0}}
    p.update(kw);return p


def test_clean_page_is_untouched():
    p=page();assert check(p)==[] and p==page()


def test_vat_inclusive_grand_total_and_pre_tax_total():
    p=page(summary={'total_amount':2000.0,'discount':0,'vat_amount':130.84,'grand_total':1869.16})
    n=check(p);assert p['summary']['grand_total']==2000.0 and {x['reason'] for x in n}=={'vat_inclusive_rows_equal_grand_total'}
    p=page(summary={'total_amount':1000,'discount':0,'vat_amount':130.84,'grand_total':2130.84})
    check(p);assert p['summary']['grand_total']==2000.0 and p['summary']['total_amount']==1869.16


def test_vat_exclusive_grand_total_ignores_withholding():
    p=page(items=[{'description':'crane','quantity':1,'unit_price':7000,'amount':7000}],
           summary={'total_amount':7000.0,'discount':0,'vat_amount':490.0,'grand_total':7280.0})
    check(p);assert p['summary']['grand_total']==7490.0


def test_vat_that_fits_neither_rule_is_left_alone():
    p=page(summary={'total_amount':2000.0,'discount':0,'vat_amount':55.0,'grand_total':1999.0})
    assert check(p)==[]


def test_buyer_equal_seller_and_bad_document_numbers():
    p=page(buyer={'tax_id':'0105554032248'});n=check(p)
    assert p['buyer']['tax_id']=='0105554032248' and n[0]['reason']=='buyer_and_seller_tax_id_identical_review'   # flag only (default)
    for bad in ('0105554032248','00001-บริษัท ภารกิจ จำกัด'):
        p=page(document_number=bad);check(p);assert p['document_number'] is None
    p=page(document_number='TI2607-02757');assert check(p)==[]


def test_fuel_swap_and_inconsistent_rows():
    p=page(items=[{'description':'HI DIESEL S','quantity':36.74,'unit_price':21.775,'amount':800.0}],
           summary={'total_amount':747.66,'discount':0,'vat_amount':52.34,'grand_total':800.0})
    check(p);assert (p['items'][0]['quantity'],p['items'][0]['unit_price'])==(21.775,36.74)
    p=page(items=[{'description':'HIDIESEL','quantity':34.998,'unit_price':800.0,'amount':800.0}])
    check(p);assert p['items'][0]['quantity'] is None and p['items'][0]['unit_price'] is None
    p=page(items=[{'description':'paper','quantity':10,'unit_price':12.345,'amount':123.45}])
    assert check(p)==[]                       # not fuel: never swapped


def test_unknown_schemas_pass_through():
    p={'asset_id':'A1','grand_total':5,'weird':[1,2]};assert check(copy.deepcopy(p))==[] and p=={'asset_id':'A1','grand_total':5,'weird':[1,2]}


def test_fix_that_would_break_schema_is_reverted(monkeypatch):
    import io,json
    from PIL import Image
    from app.v2_shaped_extract import extract_shaped
    task,schema=requested_shape('Read. Requested JSON structure: {"document_number":string,"seller":{"tax_id":string|null}}')
    b=io.BytesIO();Image.new('RGB',(32,32)).save(b,format='PNG')
    chat=lambda *a,**k:json.dumps({'document_number':'0105554032248','seller':{'tax_id':'0105554032248'}})
    r=extract_shaped(b'',task,schema,lambda _:[b.getvalue()],lambda _:'',chat,include_evidence=True)
    assert r['result']['document_number']=='0105554032248' and 'corrections' not in r   # non-nullable: kept


def test_corrections_reported_in_evidence_envelope(monkeypatch):
    import io,json
    from PIL import Image
    from app.v2_shaped_extract import extract_shaped
    task,schema=requested_shape('Read. Requested JSON structure: {"document_number":string|null,"summary":{"total_amount":number|null,"vat_amount":number|null,"grand_total":number|null}}')
    b=io.BytesIO();Image.new('RGB',(32,32)).save(b,format='PNG')
    chat=lambda *a,**k:json.dumps({'document_number':'X1','summary':{'total_amount':7000,'vat_amount':490,'grand_total':7280}})
    r=extract_shaped(b'',task,schema,lambda _:[b.getvalue()],lambda _:'',chat,include_evidence=True)
    assert r['result']['summary']['grand_total']==7490 and r['corrections'][0]['changes'][0]['reason']=='vat_exclusive_grand_total'
    monkeypatch.setenv('V2_POSTCHECK','0')
    r=extract_shaped(b'',task,schema,lambda _:[b.getvalue()],lambda _:'',chat,include_evidence=True)
    assert r['result']['summary']['grand_total']==7280 and 'corrections' not in r


def test_identical_tax_ids_modes(monkeypatch):
    monkeypatch.setenv('V2_POSTCHECK_SAME_TAX','null_both')
    p=page(buyer={'tax_id':'0105554032248'});check(p);assert p['buyer']['tax_id'] is None and p['seller']['tax_id'] is None
    monkeypatch.setenv('V2_POSTCHECK_SAME_TAX','null_buyer')
    p=page(buyer={'tax_id':'0105554032248'});check(p);assert p['buyer']['tax_id'] is None and p['seller']['tax_id']=='0105554032248'


def test_line_discount_and_thousand_separator():
    p=page(items=[{'description':'pad','quantity':125,'unit_price':38,'amount':4275}],summary={'total_amount':4275,'discount':0,'vat_amount':299.25,'grand_total':4574.25})
    assert check(p)==[] and p['items'][0]['quantity']==125          # 10% line discount is consistent
    p=page(items=[{'description':'ring','quantity':1200,'unit_price':2500,'amount':3000}],summary={'total_amount':3000,'discount':0,'vat_amount':210,'grand_total':3210})
    n=check(p);assert p['items'][0]['unit_price']==2.5 and n[0]['reason']=='unit_price_thousand_separator_misread'
