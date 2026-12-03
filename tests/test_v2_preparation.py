import io
from PIL import Image, ImageDraw
from app import invoice_v2 as v


def test_elapsed_rollover_at_minute():
    assert v.elapsed(59.9999)=={'total_seconds':60.0,'minutes':1,'seconds':0.0}
    assert v.elapsed(125.4321)=={'total_seconds':125.432,'minutes':2,'seconds':5.432}


def test_misread_thousands_separator_cannot_be_a_valid_quantity():
    assert not v.row_product_matches(27218.0,36.74,1000)
    assert v.row_product_matches(21.775,36.74,800)
    assert not v.row_product_matches(21.775,36.79,800)


def test_insurance_net_is_labeled_total_including_stamp_not_premium():
    from app.invoice_v2 import insurance_net
    rows=['เบี้ยประกันภัย 100.00 บาท','อากรแสตมป์ 1.00 บาท','รวมเงิน 101.00 บาท','ภาษีมูลค่าเพิ่ม 7.07 บาท','รวมเป็นเงิน 108.07 บาท']
    assert insurance_net(rows,7.07,108.07)==101.00
    assert insurance_net(rows,7.07,108.70) is None


def test_focus_trims_white_paper_not_outer_ink():
    im=Image.new('RGB',(1000,1300),'white');d=ImageDraw.Draw(im)
    for y in range(340,1000,20): d.rectangle((310,y,620,y+3), fill='#555555')
    d.rectangle((285,270,295,280),fill='#aaaaaa')
    buff=io.BytesIO();im.save(buff,format='PNG');prepared=v.focus_receipt(buff.getvalue());result=Image.open(io.BytesIO(prepared))
    assert result.width<650 and result.height<1100
    assert sum(1 for p in result.convert('L').getdata() if p==170)==121
