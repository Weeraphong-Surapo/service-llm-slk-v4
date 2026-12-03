from app import v2_local_ocr as o


def test_only_replace_invalid_id_with_locally_read_checksummed_tax_token():
    words=[(0,0,30,10,'เลขประจำตัวผู้เสียภาษี0105550090936')]
    text='ลูกค้า ABC เลขประจำตัวผู้เสียภาษี 01055550090936'
    out,changes=o.corroborate_id(text,words)
    assert out.endswith('0105550090936') and changes=={'01055550090936':'0105550090936'}
    assert o.corroborate_id('กรมธรรม์ 01055550090936',words)[1]=={}
    assert o.corroborate_id(text,[(0,0,30,10,'อ้างอิง0105550090936')])[1]=={}


def test_do_not_create_row_crop_from_footer():
    assert o.item_box([(1,2,20,10,'ยอดรวม'),(30,2,40,10,'100.00')],200,200) is None
