from app import v2_thai as T
from app.v2_enforce import thai_spelling


def test_business_words_restored():
    assert T.fix_words('บรีษัท ทดสอบ จากัด')[0] == 'บริษัท ทดสอบ จำกัด'
    assert T.fix_words('ใบสั่งชื้อ เลขประจำตัวผูเสียภาษี')[0] == 'ใบสั่งซื้อ เลขประจำตัวผู้เสียภาษี'
    assert T.fix_words('อ่าเภอเมือง')[0] == 'อำเภอเมือง'


def test_real_words_untouched():
    for s in ('บริษัท ซีพี ออลล์ จำกัด (มหาชน)', 'ขายซาก ขายชาก', 'กล่องนอกแบร์ลูกท้อผงบ๊วย', 'ส่วนลดพิเศษ',
              'ค่าบริการขนส่ง', 'IVB4710020 0105516001101'):
        assert T.fix_words(s) == (s, [])


def test_normalize_sara_am():
    assert T.normalize('ตําบล') == 'ตำบล'


def test_address_place_names():
    assert T.fix_address('56 ซอยบางกระดิ 16 แขวงแสนดา เขตบางซุ้มเทียน กรุงเทพฯ 10150')[0] == \
        '56 ซอยบางกระดิ 16 แขวงแสมดำ เขตบางขุนเทียน กรุงเทพฯ 10150'
    assert T.fix_address('แขวงบางซือ เขตบางซือ กรุงเทพมหานคร 10800')[0] == 'แขวงบางซื่อ เขตบางซื่อ กรุงเทพมหานคร 10800'
    assert T.fix_address('แขวงคลองสาม เขตคลองสาม กรุงเทพมหานคร 10600')[0] == 'แขวงคลองสาน เขตคลองสาน กรุงเทพมหานคร 10600'


def test_address_valid_or_unclear_kept():
    ok = '654 ถนนเพชรเกษม แขวงวัดท่าพระ เขตบางกอกใหญ่ กทม. 10600'
    assert T.fix_address(ok) == (ok, [], [])
    # every part is a real name but they disagree: reported, never guessed
    bad = '205 ซอยท่าข้าม 8 แขวงแสนสุข เขตบางซื่อ กรุงเทพฯ 10150'
    assert T.fix_address(bad) == (bad, [], ['address_parts_disagree'])
    # two spellings of one place
    s = 'แขวงจักรวรรดิ เขตสัมพันธวงศ์ กรุงเทพฯ 10100'
    assert T.fix_address(s)[0] == s


def test_enforce_fields():
    rec = {'buyer_name': 'บรีษัท พงษ์จิตต์ จำกัด', 'buyer_address': 'แขวงแสนดา เขตบางขุนเทียน กรุงเทพฯ 10150',
           'items': [{'name': 'ขายชาก', 'amount': '10.00'}], 'doc_no': 'IVB4710020'}
    changes = []
    thai_spelling(rec, changes)
    assert rec['buyer_name'] == 'บริษัท พงษ์จิตต์ จำกัด'
    assert rec['buyer_address'] == 'แขวงแสมดำ เขตบางขุนเทียน กรุงเทพฯ 10150'
    assert rec['items'][0]['name'] == 'ขายชาก' and rec['doc_no'] == 'IVB4710020'
    assert {c['reason'] for c in changes} == {'thai_spelling'} and len(changes) == 2


def test_raw_text_shape():
    from app.v2_text import as_raw
    out = as_raw({'mode': 'text', 'pages': [], 'text': '', 'chunks': [{'x': 1}]})
    assert out['mode'] == 'raw_text' and 'chunks' not in out
