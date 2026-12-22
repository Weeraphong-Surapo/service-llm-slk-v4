from app import v2_ocr as O
from app import v2_verify as VF

OWN = '0105535055271'      # the client's own company (the buyer on its purchase documents)
SCG = '0105556020301'


def blk(i, text, x0, y0, x1, y1, conf=0.96):
    return O.OCRBlock(f'b{i}', text, (x0, y0, x1, y1), conf, 'paddleocr')


def scg_page():
    """A scanned SCG tax invoice: issuer header at the top right, our company in the customer box on the left."""
    b = [blk(1, 'ใบกำกับภาษี/ใบแจ้งหนี้', 1400, 140, 1750, 175),
         blk(2, 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัค', 2070, 155, 2600, 190),
         blk(3, '1 ถนนปูนซิเมนต์ไทย แขวงบางซื่อ', 2068, 200, 2500, 235),
         blk(4, 'ชื่อลูกค้า', 119, 275, 300, 310),
         blk(5, 'บจก. พงษ์เจริญศิลป์บรรจุภัณฑ์', 386, 280, 800, 315),
         blk(6, 'กรุงเทพมหานคร 10800', 2068, 278, 2400, 313),
         blk(7, 'โทร. 02-586-5555', 2073, 317, 2400, 350),
         blk(8, 'เลขประจำตัวผู้เสียภาษีอากร ' + SCG, 2069, 347, 2700, 380),
         blk(9, 'เลขประจำตัวผู้เสียภาษีอากร ' + OWN, 128, 552, 700, 585),
         blk(10, 'รหัสลูกค้า', 128, 588, 260, 620), blk(11, '1003274', 280, 593, 400, 625),
         blk(12, 'เลขที่', 2800, 573, 2870, 600), blk(13, '0431476975', 2877, 582, 3050, 615)]
    return O.OCRPage(1, 3484, 2464, 300, b'', b)


def rec(code, name, tax):
    return {'document': {'Code': code, 'Name1': name, 'TaxNo': tax, 'Address': None, 'Telephone': None,
                         'AccountCode': None, 'PersonType': None}, 'assistant_message': None}


TASK_TAX = 'อ่านใบกำกับภาษีซื้อ เพื่อสร้างข้อมูลเจ้าหนี้ (ผู้ขาย)\nCode: ต้องเท่ากับ TaxNo ของผู้ขาย (เลข 13 หลัก) ทุกแถว\nName1: ชื่อนิติบุคคลภาษาไทยของผู้ขาย'
TASK_REGISTER_ONLY = ('# 1.1.1 รายละเอียดเจ้าหนี้\n- Code: รหัสเจ้าหนี้ของทะเบียนบริษัทที่กำลังนำเข้า หากยืนยันไม่ได้ให้ null ห้ามใช้เลขภาษี เลขที่บิล '
                      'หรือชื่อแทนรหัส\n- Name1: ชื่อผู้ขาย ใช้ชื่อภาษาไทยเป็นหลัก')


def test_customer_code_becomes_vendor_tax_id_and_misspelt_name_is_fixed():
    r = rec('1003274', 'บริษัท ซายามคราฟท์อุตสาหกรรม จำกัด', SCG)
    VF.verify(r, scg_page(), read=None, task=TASK_TAX, own_ids={OWN})
    d = r['document']
    assert d['Code'] == SCG and d['TaxNo'] == SCG
    assert d['Name1'] == 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด'


def test_own_company_as_creditor_is_replaced_by_the_issuer():
    r = rec(OWN, 'บริษัท พงษ์เจริญศิลป์ บรรจุภัณฑ์ จำกัด', OWN)
    r['document']['Address'] = '205 ซอยท่าข้าม 8'
    VF.verify(r, scg_page(), read=None, task=TASK_TAX, own_ids={OWN})
    d = r['document']
    assert d['TaxNo'] == SCG and d['Code'] == SCG
    assert d['Name1'] == 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด' and d['Address'] is None


def test_pos_id_in_tax_no_is_replaced_and_bill_number_code_cleared():
    r = {'document': {'records': [{'Code': '0431476975', 'Name1': 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', 'TaxNo': '1310318POS ID#1',
                                   'Address': None, 'Telephone': None, 'AccountCode': None, 'PersonType': None}]}}
    ch = VF.verify(r, scg_page(), read=None, task=TASK_REGISTER_ONLY, own_ids={OWN})
    d = r['document']['records'][0]
    assert d['TaxNo'] == SCG and d['Code'] is None
    assert any(c['field'] == 'document.records[0].TaxNo' for c in ch)


def test_correct_record_is_left_alone():
    r = rec(SCG, 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', SCG)
    VF.verify(r, scg_page(), read=None, task=TASK_TAX, own_ids={OWN})
    assert r['document'] == rec(SCG, 'บริษัท สยามคราฟท์อุตสาหกรรม จำกัด', SCG)['document']


def test_scanned_register_page_is_not_treated_as_an_invoice():
    p = scg_page(); p.blocks.append(blk(20, 'รหัสเจ้าหนี้', 100, 700, 300, 730))
    r = rec('S0000001', 'บริษัท ซายามคราฟท์อุตสาหกรรม จำกัด', None)
    VF.verify(r, p, read=None, task=TASK_REGISTER_ONLY, own_ids={OWN})
    assert r['document']['Code'] == 'S0000001' and r['document']['Name1'].startswith('บริษัท ซายาม')


def receipt_page(vendor_id_read=True):
    """A thermal fuel receipt: issuer and its id on top, the buyer printed below the item lines with no label."""
    b = [blk(1, 'บริษัท พี.เอ.เอ็น. ออยล์ จำกัด', 900, 900, 1500, 940),
         blk(2, '59 หมู่ 5 ต.แพรกหนามแดง', 900, 950, 1500, 990)]
    if vendor_id_read:
        b.append(blk(3, 'เลขประจำตัวผู้เสียภาษี 0107545000209', 880, 1100, 1550, 1140))
    b += [blk(4, 'เลขที่ : IV0000005953', 800, 1250, 1300, 1290),
          blk(5, 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด', 800, 1400, 1500, 1440),
          blk(6, 'ราคา 40.84 31.342 1,280.00', 800, 1700, 1600, 1740),
          blk(7, 'เลขประจำตัวผู้เสียภาษี 0105550090936', 800, 2300, 1500, 2340),
          blk(8, 'รวมทั้งสิ้น 1,280.00', 800, 2600, 1600, 2640)]
    return O.OCRPage(1, 2464, 3484, 300, b'', b)


def test_receipt_buyer_id_below_the_items_is_not_taken_for_the_vendor():
    r = {'document': {'records': [{'Code': 'TI2611-00134', 'Name1': 'บริษัท พี.เอ.เอ็น. ออยล์ จำกัด', 'TaxNo': '1310318POS ID#1',
                                   'Address': None, 'Telephone': None, 'AccountCode': None, 'PersonType': None}]}}
    VF.verify(r, receipt_page(vendor_id_read=False), read=None, task=TASK_REGISTER_ONLY)
    d = r['document']['records'][0]
    assert d['TaxNo'] is None and d['Code'] is None       # only the buyer's id is readable: nothing to take
    r['document']['records'][0]['TaxNo'] = '1310318POS ID#1'
    VF.verify(r, receipt_page(), read=None, task=TASK_REGISTER_ONLY)
    assert r['document']['records'][0]['TaxNo'] == '0107545000209'


def test_thirteen_digit_id_with_failing_check_digit_is_kept():
    r = rec(None, 'บริษัท พี.เอ.เอ็น. ออยล์ จำกัด', '0755557000152')
    VF.verify(r, receipt_page(vendor_id_read=False), read=None, task=TASK_REGISTER_ONLY)
    assert r['document']['TaxNo'] == '0755557000152'


def test_code_follows_a_thirteen_digit_tax_no_even_with_a_failing_check_digit():
    r = rec('TI2611-01371', 'บริษัท พี.เอ.เอ็น. ออยล์ จำกัด', '0755557000152')
    VF.verify(r, receipt_page(vendor_id_read=False), read=None, task=TASK_TAX)
    assert r['document']['Code'] == '0755557000152'


def test_buyer_name_is_kept_while_its_id_stays():
    p = receipt_page(vendor_id_read=False)
    p.blocks.append(blk(9, 'ชื่อและที่อยู่', 100, 1380, 400, 1420))
    r = rec(None, 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด', '0105550090936')
    VF.verify(r, p, read=None, task=TASK_TAX)
    assert r['document']['Name1'] == 'บริษัท เบสท์ มูฟวิ่งแอนด์เซอร์วิส จำกัด'
