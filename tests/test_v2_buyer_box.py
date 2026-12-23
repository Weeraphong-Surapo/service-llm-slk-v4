from app import v2_ocr as O
from app import v2_buyer_box as B


def blk(i, text, x0, y0, x1, y1, conf=0.95):
    return O.OCRBlock(f'b{i}', text, (x0, y0, x1, y1), conf, 'paddleocr')


def faded_page():
    """A yellow copy: issuer header on top, a pale customer box the OCR reads with misspelt Thai."""
    b = [blk(1, 'บริษัท พงษ์เจริญศิลป์ บรรจุภัณฑ์ จำกัด', 500, 60, 1800, 120),
         blk(2, '205 ซอยท่าข้าม 8 แขวงแสมดำ เขตบางขุนเทียน กรุงเทพฯ 10150 สำนักงานใหญ่', 500, 140, 1900, 180),
         blk(3, 'ชื่อลูกค้า', 100, 520, 300, 560), blk(4, 'บริษัท พงษ์ชิตด์ จีกัต', 400, 520, 900, 560, 0.74),
         blk(5, 'ที่อยู่', 100, 600, 220, 640), blk(6, '6S4 Nพรม)', 400, 600, 700, 640, 0.32),
         blk(7, 'แนวงรัศทำาพระ เหคาางกอกใหญ่ กกม10600', 400, 680, 1200, 720, 0.72),
         blk(8, 'เลขประจำตัวผู้เสียภาษีอากร 0105516001101 สำนักงานใหญ่', 400, 760, 1400, 800, 0.79)]
    return O.OCRPage(1, 2500, 3500, 300, b'', b, 'paddleocr')


def rec(addr):
    return {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด', 'buyer_address': addr}}


def test_invented_district_is_replaced_from_postcode_and_ocr_line():
    r = rec('654 ถนนพหลโยธิน แขวงจตุจักร เขตดุสิต กรุงเทพฯ 10600')
    assert B.fix(r, faded_page())
    assert r['document']['buyer_address'] == '654 ถนนพหลโยธิน แขวงวัดท่าพระ เขตบางกอกใหญ่ กรุงเทพฯ 10600'


def test_issuer_address_in_buyer_field_loses_the_issuer_street():
    r = rec('205 ซอยท่าข้าม 8 แขวงแสนสุข เขตบางซื่อ กรุงเทพฯ 10150 สำนักงานใหญ่')
    B.fix(r, faded_page())
    assert r['document']['buyer_address'] == 'แขวงวัดท่าพระ เขตบางกอกใหญ่ กรุงเทพฯ 10600'


def test_consistent_address_is_left_alone():
    a = '654 ถนนเพชรเกษม แขวงวัดท่าพระ เขตบางกอกใหญ่ กทม.10600'
    r = rec(a)
    assert B.fix(r, faded_page()) == [] and r['document']['buyer_address'] == a


def test_hook_runs_in_the_verified_pipeline():
    import inspect
    from app import invoice_v2
    assert 'v2_buyer_box.fix(rec,page)' in inspect.getsource(invoice_v2.verified_extract)


def test_province_address_keeps_the_printed_words():
    assert B._render('เลขที่ 53', ('ประชาธิปัตย์', 'ธัญบุรี', 'ปทุมธานี'), '12130', 'เลขที่ 53 ตำบลประชาพิจิตร อำเภอเลียบ จังหวัดปทุมธานี 12130') \
        == 'เลขที่ 53 ตำบลประชาธิปัตย์ อำเภอธัญบุรี จังหวัดปทุมธานี 12130'
