from decimal import Decimal
import pymupdf as pdf
from app.v2_adaptive import native_record, totals_in_rows, target_keys
from app.v2_output_shape import requested_shape


def shape(s):return requested_shape('Requested JSON structure: '+s)[1]


def test_native_words_labelled_zeros_and_unknown_not_guessed():
    with pdf.open() as d:
        p=d.new_page();p.insert_text((20,50),'Asset ID: 00047');p.insert_text((20,80),'Defects: 0')
        assert native_record(p,shape('{"asset_id":string,"defects":number}'))=={'asset_id':'00047','defects':0}
        assert native_record(p,shape('{"asset_id":number}')) is None
        assert native_record(p,shape('{"signature":boolean|null}')) is None


def test_no_native_for_hidden_or_scanned_overlay():
    with pdf.open() as d:
        p=d.new_page();p.insert_text((20,50),'Grand total: 999.00',render_mode=3)
        assert native_record(p,shape('{"grand_total":number|null}')) is None


def test_do_not_take_payment_or_subtotal_as_total():
    assert totals_in_rows(['Subtotal 100.00','VAT 7.00','Payment 107.00'])=={}
    assert totals_in_rows(['GRAND TOTAL 107.00','Grand Total 109.00'])=={}
    assert totals_in_rows(['จำนวนเงินรวมทั้งสิ้น GRAND TOTAL 107.00 บาท'])=={'grand_total':Decimal('107.00')}
    assert target_keys(shape('{"items":[{"quantity":number}]}')) is None


def test_adaptive_native_20_pages_no_reader_calls(monkeypatch):
    from fastapi.testclient import TestClient
    from app import invoice_v2 as v
    monkeypatch.setattr(v,'chat',lambda *a,**k: (_ for _ in ()).throw(AssertionError('unexpected model call')))
    with pdf.open() as doc:
        for i in range(1,21):
            p=doc.new_page();p.insert_text((30,60),'Asset ID: A'+str(i));p.insert_text((30,100),f'Grand total: {i}.00')
        raw=doc.tobytes()
    response=TestClient(v.app).post('/api/v2/extract',files={'file':('fixture.pdf',raw)},data={'speed':'adaptive','include_evidence':'true','prompt':'Read both labels. Requested JSON structure: {"asset_id":string|null,"grand_total":number|null}'})
    assert response.status_code==200
    assert response.json()['result']==[{'asset_id':'A'+str(i),'grand_total':i} for i in range(1,21)]
    assert len(response.json()['page_routes'])==20
