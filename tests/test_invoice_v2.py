import io
from PIL import Image
from fastapi.testclient import TestClient
from app import invoice_v2 as v


def sample():
    return dict(doc_type='tax_invoice_buy',number='IV1',date='01/01/2569',seller=dict(name='A',tax_id='0125563025852',branch_code='00000'),buyer=dict(name='B',tax_id='0105550090936',branch_code=None),items=[dict(description='fuel',quantity=1,unit_price=None,amount='1,070.00',vat_basis='inclusive',vat_rate=7,printed_line_vat=None)],subtotal_net=1000,vat_amount=70,total_amount=1070,warnings=[])


def test_split_keeps_printed_value_and_ids():
    d=v.finalize(v.Candidate.model_validate(sample()),1,'0105550090936','''IV1 01/01/2569
Seller: A Tax ID: 0125563025852 Branch code: 00000
Buyer: B Tax ID: 0105550090936
<table><tr><td>Description</td><td>Quantity</td><td>Amount</td></tr><tr><td>fuel</td><td>1</td><td>1,070.00</td></tr><tr><td>VAT 7%</td><td>70.00</td></tr></table>
Subtotal 1,000.00''')
    assert d.items[0].amount==1070 and d.items[0].net_amount==1000 and d.items[0].line_vat_amount==70
    assert d.seller.branch_code=='00000' and d.doc_type=='tax_invoice_buy'
    assert 'buyer.branch_code:missing' in d.warnings


def test_unknown_basis_and_owner_never_invent():
    x=sample(); x['items'][0]['vat_basis']='unknown'; x['items'][0]['description']=None
    d=v.finalize(v.Candidate.model_validate(x),1,None,'1,070.00')
    assert d.items==[] and 'no_priced_items_confirmed' in d.warnings and d.doc_type=='unknown'


def test_route_serializes_json_and_rejects_invalid_upload(monkeypatch):
    client=TestClient(v.app); assert client.post('/api/v2/ocr',files={'file':('x.pdf',b'notpdf','application/pdf')}).status_code==422
    b=io.BytesIO(); Image.new('RGB',(100,100),'white').save(b,format='PNG')
    calls=[]
    def fake(img,owner):
        calls.append(img); return v.Candidate.model_validate(sample()),'1,070.00'
    monkeypatch.setattr(v,'extract',fake)
    r=client.post('/api/v2/ocr',files={'file':('x.png',b.getvalue(),'image/png')}); assert r.status_code==200
    assert r.json()['documents'][0]['review_required'] and len(calls)==1
