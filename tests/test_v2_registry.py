from test_v2_validate_exceptions import _vpage

import pytest

from app import v2_registry as R


@pytest.fixture(autouse=True)
def _no_entrepreneur_api(monkeypatch):
    monkeypatch.delenv('ENTREPRENEUR_API_KEY', raising=False)  # tests opt in; never the real API


def _page():
    return _vpage([('บริษัท ผู้ขาย จำกัด', (300, 40, 900, 90), 0.9), ('ชื่อลูกค้า', (40, 300, 160, 340), 0.9),
                   ('บริษัท พงษ์จิตต์ จำกัด', (200, 300, 600, 340), 0.95),
                   ('เลขประจำตัวผู้เสียภาษี 0105516001101', (200, 400, 900, 440), 0.95), ('x', (10, 2800, 20, 2810), 0.9)])


def test_learn_from_proved_reading_then_fill_only_empty(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    pg = _page()
    R.learn('k1', {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด'}}, pg, [])
    faded = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': None}}
    ch = []; R.fill('k1', faded, ch)
    assert faded['document']['buyer_name'] == 'บริษัท พงษ์จิตต์ จำกัด' and ch[0]['reason'] == 'buyer_name_from_customer_registry'
    read = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท อื่น จำกัด'}}
    R.fill('k1', read, []); assert read['document']['buyer_name'] == 'บริษัท อื่น จำกัด'      # present: never changed
    other = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': ''}}
    R.fill('k2', other, []); assert other['document']['buyer_name'] == ''                     # per API key


def test_unproved_or_issuer_or_rule_filled_names_are_not_learned(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    pg = _page()
    R.learn('k', {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท ไม่มีในหน้า จำกัด'}}, pg, [])
    R.learn('k', {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท ผู้ขาย จำกัด'}}, pg, [])
    R.learn('k', {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด'}}, pg, [], {'document.buyer_name'})
    R.learn('k', {'document': {'buyer_tax_id': '0105557056423', 'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด'}}, pg, [])  # id not printed
    assert R.lookup('k', '0105516001101') is None and R.lookup('k', '0105557056423') is None


def test_split_sightings_are_not_used(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    with R.closing(R._db(str(tmp_path / 'c.sqlite'))) as c, c:
        c.executemany('INSERT INTO names VALUES(?,?,?,?,0)', [('k', '0105516001101', 'A', 2), ('k', '0105516001101', 'B', 2)])
    assert R.lookup('k', '0105516001101') is None
    monkeypatch.setenv('V2_CUSTOMER_REGISTRY', '0')
    assert R.lookup('k', '0105516001101') is None


def test_task_list_feeds_registry_and_replaces_unprinted_guess(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    R.learn_task('k', 'ลูกค้าประจำ เช่น บริษัท พงษ์จิตต์ จำกัด (0105516001101), บริษัท นำง่ายฮง จำกัด (0105557056423)')
    pg = _vpage([('ชื่อลูกค้า', (40, 300, 160, 340), 0.9), ('บริษท พงษ์ธิตศ์ จำกัด', (200, 300, 600, 340), 0.6), ('x', (10, 2800, 20, 2810), 0.9)])
    guess = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์ชัยศักดิ์ จำกัด'}}
    R.fill('k', guess, [], pg); assert guess['document']['buyer_name'] == 'บริษัท พงษ์จิตต์ จำกัด'
    pg2 = _vpage([('บริษัท สยามฟู้ดส์ จำกัด', (200, 300, 600, 340), 0.95), ('x', (10, 2800, 20, 2810), 0.9)])
    printed = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท สยามฟู้ดส์ จำกัด'}}
    R.fill('k', printed, [], pg2); assert printed['document']['buyer_name'] == 'บริษัท สยามฟู้ดส์ จำกัด'


def _pcp(no_text):
    return _vpage([('บริษัท ผู้ขาย จำกัด', (150, 20, 450, 45), 0.9), ('0105535055271', (785, 188, 919, 217), 1.0),
                   ('ชื่อลูกค้า', (27, 189, 90, 218), 0.9), (no_text, (800, 235, 900, 270), 0.9),
                   ('654 ถนนเพชรเกษม แขวงวัดท่าพระ เขตบางกอกใหญ่ กทม. 10600', (100, 225, 450, 250), 0.95),
                   ('บริษัท พงษ์จิตต์ จำกัด', (100, 197, 300, 220), 0.95),
                   ('เลขประจำตัวผู้เสียภาษีอากร 0105516001101 สำนักงานใหญ่', (100, 285, 495, 315), 0.9), ('x', (5, 1400, 10, 1405), 0.9)])


def test_issuer_prefix_and_address_learned_then_applied(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    clean = {'document': {'doc_no': 'IVB4710009', 'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด',
                          'buyer_address': '654 ถนนเพชรเกษม แขวงวัดท่าพระ เขตบางกอกใหญ่ กทม. 10600'}}
    R.learn('k', clean, _pcp('IVB4710009'), [])
    faded_pg = _vpage([('0105535055271', (785, 188, 919, 217), 1.0), ('ชื่อลูกค้า', (27, 189, 90, 218), 0.9),
                       ('บริษท พงษ์ธิตศ์ จำกัด', (106, 197, 271, 232), 0.6), ('x', (5, 1400, 10, 1405), 0.9)])
    rec = {'document': {'doc_no': 'TVB-4710020', 'tax_no': 'TVB-4710020', 'buyer_tax_id': '0105516001101',
                        'buyer_name': 'บริษัท พงษ์ชัย จำกัด', 'buyer_address': '654 ถนนเพชรเกษม แขวงบางนาทิศใต้ เขตบางนา'}}
    ch = []; R.fill('k', rec, ch, faded_pg); R.fix_prefix('k', rec, faded_pg, [], ch)
    assert rec['document'] == {'doc_no': 'IVB4710020', 'tax_no': 'IVB4710020', 'buyer_tax_id': '0105516001101',
                               'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด', 'buyer_address': '654 ถนนเพชรเกษม แขวงวัดท่าพระ เขตบางกอกใหญ่ กทม. 10600'}
    other = {'document': {'doc_no': 'SR4710020'}}
    R.fix_prefix('k', other, faded_pg, [], []); assert other['document']['doc_no'] == 'SR4710020'   # not a look-alike


def test_prefix_variants_prefer_invoice_form(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    R._bump('prefixes', 'k', '0105535055271', 'TVB', 2); R._bump('prefixes', 'k', '0105535055271', 'IVB', 1)
    assert R._prefix('k', '0105535055271') == 'IVB'
    R._bump('prefixes', 'k', '0105530035778', 'SR', 3)
    assert R._prefix('k', '0105530035778') == 'SR'


def test_number_shape_reread_fills_missing_and_short_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    for n in ('IVB4710009', 'IVB4710020', 'IVB4710027'):
        R._bump('numbers', 'k', '0105535055271', n); R._bump('prefixes', 'k', '0105535055271', 'IVB')
    pat, lead = R.number_shape('k', '0105535055271')
    assert lead == 'IVB4710' and pat.fullmatch('IVB4710025') and not pat.fullmatch('IVB47110025')
    pg = _vpage([('0105535055271', (785, 188, 919, 217), 1.0), ('เลขที่', (787, 235, 837, 280), 0.9), ('x', (10, 1390, 20, 1395), 0.9)])
    chat = lambda *a, **k: '{"number": "IVB4710025"}'
    rec = {'document': {'doc_no': None, 'tax_no': None}}
    ch = []; R.fix_number_shape('k', rec, pg, [], ch, chat)
    assert rec['document']['doc_no'] == 'IVB4710025' and ch[0]['reason'] == 'document_number_issuer_shape_crop'
    short = {'document': {'doc_no': 'IVB471002', 'tax_no': 'IVB471002'}}
    R.fix_number_shape('k', short, pg, [], [], lambda *a, **k: '{"number": "IVB4710027"}')
    assert short['document'] == {'doc_no': 'IVB4710027', 'tax_no': 'IVB4710027'}
    far = {'document': {'doc_no': 'IVB471002'}}
    R.fix_number_shape('k', far, pg, [], [], lambda *a, **k: '{"number": "IVB4719999"}')   # not one digit away: kept
    assert far['document']['doc_no'] == 'IVB471002'
    ok = {'document': {'doc_no': 'IVB4710020'}}
    R.fix_number_shape('k', ok, pg, [], [], lambda *a, **k: 1 / 0)          # fits: never re-read


def test_entrepreneur_api_fills_unsure_name_and_address(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    calls = []
    def fake(tid):
        calls.append(tid)
        return 'บริษัท พงษ์จิตต์ จำกัด', '654 ถนนเพชรเกษม'
    monkeypatch.setattr(E, '_fetch', fake)
    rec = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': None, 'buyer_address': ''}}
    ch = []; R.fill('k1', rec, ch, _page())
    assert rec['document']['buyer_name'] == 'บริษัท พงษ์จิตต์ จำกัด' and rec['document']['buyer_address'] == '654 ถนนเพชรเกษม'
    assert {c['reason'] for c in ch} == {'buyer_name_from_entrepreneur_api', 'buyer_address_from_entrepreneur_api'}
    rec2 = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': None, 'buyer_address': ''}}
    R.fill('k1', rec2, [], _page()); assert calls == ['0105516001101']                         # second call served from cache
    shown = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด'}}
    R.fill('k1', shown, [], _page()); assert shown['document']['buyer_name'] == 'บริษัท พงษ์จิตต์ จำกัด'  # page shows it: untouched


def test_entrepreneur_api_off_or_failing_changes_nothing(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    rec = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': None}}
    R.fill('k', rec, [], _page()); assert rec['document']['buyer_name'] is None                # no key: off
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    def boom(tid): raise TimeoutError()
    monkeypatch.setattr(E, '_fetch', boom)
    R.fill('k', rec, [], _page()); assert rec['document']['buyer_name'] is None                # error: skipped, not cached


def test_entrepreneur_name_form():
    from app import v2_entrepreneur as E
    assert E.full_name({'legal_name': 'พงษ์จิตต์ จำกัด', 'juristic_type': 'บริษัทจำกัด'}) == 'บริษัท พงษ์จิตต์ จำกัด'
    assert E.full_name({'legal_name': 'บริษัท เอ จำกัด (มหาชน)', 'juristic_type': 'บริษัทมหาชนจำกัด'}) == 'บริษัท เอ จำกัด (มหาชน)'
    assert E.clean_address('654  ถนน แขวงก เขตเขตบางกอกใหญ่') == '654 ถนน แขวงก เขตบางกอกใหญ่'
    assert E.clean_address('111 ถนนแจ้งวัฒนะ แขวงทุ่งสองห้อง เขตหลักสี่ กรุงเทพมหานคร').endswith('กรุงเทพมหานคร 10210')
    assert E.clean_address('72 หมู่ที่ 4 ต.บางพลีใหญ่ อ.บางพลี จ.สมุทรปราการ').endswith('จ.สมุทรปราการ 10540')


SCHEMA_111 = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {'records': {'type': 'array', 'items': {
    'type': 'object', 'properties': {k: {'type': ['string', 'null']} for k in ('Code', 'Name1', 'TaxNo', 'Address', 'Telephone', 'AccountCode', 'PersonType')}}}}}}}
TASK_111 = 'PersonType: คืน "0" = บุคคลธรรมดา หรือ "1" = นิติบุคคล'


def test_creditor_records_take_api_name_address_and_keep_branch(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    api = {'0105516001101': ('บริษัท รุ่งรัตนดำรงค์ จำกัด', '1 ถนนพระราม 2 กรุงเทพมหานคร'),
           '0105537129565': ('บริษัท สรรพสินค้าเซ็นทรัล จำกัด', '9 สำนักงานใหญ่ กรุงเทพมหานคร')}
    monkeypatch.setattr(E, '_fetch', lambda t: api.get(t, (None, None)))
    recs = [{'Code': 'A1', 'Name1': 'บริษัท รุ่งรัตนด ำรังค์ จ ำกัด', 'TaxNo': '0105516001101', 'Address': None, 'PersonType': None},
            {'Code': 'A2', 'Name1': 'บริษัท สรรพสินค้าเซ็ลทรัล จ ำกัด สาขาพระราม 2', 'TaxNo': '0105537129565', 'Address': '5 สาขาพระราม 2'},
            {'Code': 'A3', 'Name1': 'นาย อ ำนวย ลันดา', 'TaxNo': None, 'Address': 'ต ำบลบึงมะลู'}]
    rec = {'document': {'records': recs}}
    ch = []; E.enrich_records(rec, SCHEMA_111, TASK_111, ch)
    assert recs[0] == {'Code': 'A1', 'Name1': 'บริษัท รุ่งรัตนดำรงค์ จำกัด', 'TaxNo': '0105516001101',
                       'Address': '1 ถนนพระราม 2 กรุงเทพมหานคร', 'PersonType': '1'}
    assert recs[1]['Name1'] == 'บริษัท สรรพสินค้าเซ็นทรัล จำกัด สาขาพระราม 2' and recs[1]['Address'] == '5 สาขาพระราม 2'  # branch kept
    assert recs[2]['Name1'] == 'นาย อำนวย ลันดา' and recs[2]['Address'] == 'ตำบลบึงมะลู'  # no tax ID: Thai marks only


def test_creditor_records_without_api_key_only_fix_thai_marks(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    rec = {'document': {'records': [{'Code': 'A', 'Name1': 'บริษัท ก จ ำกัด', 'TaxNo': '0105516001101', 'Address': None}]}}
    E.enrich_records(rec, SCHEMA_111, TASK_111, [])
    assert rec['document']['records'][0] == {'Code': 'A', 'Name1': 'บริษัท ก จำกัด', 'TaxNo': '0105516001101', 'Address': None}


def test_clean_thai_marks():
    from app.v2_register import clean_thai
    assert clean_thai('ส ำนักงาน ต ำบล') == 'สำนักงาน ตำบล'
    assert clean_thai('เเขวง ปากนํ้า') == 'แขวง ปากน้ำ' and clean_thai('จำกัด') == 'จำกัด' and clean_thai(None) is None


def test_creditor_record_values_the_page_shows_are_kept(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, '_fetch', lambda t: ('บริษัท ซัสโก้ จำกัด (มหาชน)', '1 ถนนพระราม 3 กรุงเทพมหานคร'))
    pg = _vpage([('บริษัท สยามสหบริการ จำกัด (มหาชน)', (40, 300, 600, 340), 0.95),
                 ('12 ถนนสุขุมวิท แขวงคลองตัน', (40, 350, 600, 390), 0.95), ('เขตคลองเตย กรุงเทพมหานคร', (40, 400, 600, 440), 0.95),
                 ('x', (10, 2800, 20, 2810), 0.9)])
    shown = {'Code': 'A', 'Name1': 'บริษัท สยามสหบริการ จำกัด (มหาชน)', 'TaxNo': '0105516001101',
             'Address': '12 ถนนสุขุมวิท แขวงคลองตัน เขตคลองเตย กรุงเทพมหานคร', 'PersonType': '1'}
    misread = {'Code': 'B', 'Name1': 'บริษัท สยมสหบรกา จก', 'TaxNo': '0105516001101', 'Address': None, 'PersonType': '1'}
    rec = {'document': {'records': [dict(shown), misread]}}
    ch = []; E.enrich_records(rec, SCHEMA_111, TASK_111, ch, pg)
    assert rec['document']['records'][0] == shown                                   # printed and read: untouched
    assert misread['Name1'] == 'บริษัท ซัสโก้ จำกัด (มหาชน)' and misread['Address'] == '1 ถนนพระราม 3 กรุงเทพมหานคร'


def test_single_party_object_is_filled_too(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, '_fetch', lambda t: ('บริษัท เอสแอนด์ดี อินดัสทรี้ จำกัด', '56 ซอยบางกระดี่ 16 แขวงแสมดำ เขตบางขุนเทียน กรุงเทพมหานคร 10150'))
    schema = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {
        k: {'anyOf': [{'type': 'string'}, {'type': 'null'}]} for k in ('Code', 'Name1', 'TaxNo', 'Address', 'PersonType')}}}}
    rec = {'document': {'Code': None, 'Name1': 'บริษัท เอสแอนด์ดี อินดัสทรี้ จำกัด', 'TaxNo': '0105516001101', 'Address': None, 'PersonType': None}}
    ch = []; E.enrich_records(rec, schema, TASK_111, ch)
    assert rec['document']['Address'].startswith('56 ซอยบางกระดี่') and rec['document']['PersonType'] == '1'
    assert {c['field'] for c in ch} >= {'document.Address', 'document.PersonType'}


def test_near_miss_names():
    from app.v2_entrepreneur import near_miss
    assert near_miss('บริษัท เอสแอนด์ดี อินดัสทรีจำกัด', 'บริษัท เอสแอนด์ดี อินดัสทรี้ จำกัด')
    assert near_miss('บริษัท ลิสซิ่งกสิกรไทย จำกัด', 'บริษัท ลีสซิ่งกสิกรไทย จำกัด')
    assert not near_miss('บริษัท เพาเวอร์ บาย จำกัด', 'บริษัท เพาเวอร์บาย จำกัด')                # spacing only
    assert not near_miss('บริษัท สยามสหบริการ จำกัด (มหาชน)', 'บริษัท ซัสโก้ จำกัด (มหาชน)')      # renamed
    assert not near_miss('บริษัท สตาร์โฮลดิ้งส์ จำกัด สาขาซีเอ', 'บริษัท สตาร์โฮลดิ้งส์ จำกัด')     # branch only


def test_shown_name_with_small_misreading_takes_api_name(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, '_fetch', lambda t: ('บริษัท สรรพสินค้าเซ็นทรัล จำกัด', None))
    pg = _vpage([('บริษัท สรรพสินค้าเซ็ลทรัล จำกัด สาขาพระราม 2', (40, 300, 600, 340), 0.95), ('x', (10, 2800, 20, 2810), 0.9)])
    rec = {'document': {'records': [{'Code': 'A', 'Name1': 'บริษัท สรรพสินค้าเซ็ลทรัล จำกัด สาขาพระราม 2', 'TaxNo': '0105516001101'}]}}
    E.enrich_records(rec, SCHEMA_111, TASK_111, [], pg)
    assert rec['document']['records'][0]['Name1'] == 'บริษัท สรรพสินค้าเซ็นทรัล จำกัด สาขาพระราม 2'


def test_debtor_bill_address_is_filled(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, '_fetch', lambda t: ('บริษัท ก จำกัด', '1 ถนนพระราม 2 แขวงแสมดำ เขตบางขุนเทียน กรุงเทพมหานคร 10150'))
    schema = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {
        k: {'anyOf': [{'type': 'string'}, {'type': 'null'}]} for k in ('Code', 'Name1', 'Name2', 'BillAddress', 'TaxNo', 'PersonType')}}}}
    rec = {'document': {'Code': None, 'Name1': None, 'Name2': None, 'BillAddress': None, 'TaxNo': '0105516001101', 'PersonType': None}}
    E.enrich_records(rec, schema, TASK_111, [])
    assert rec['document']['Name1'] == 'บริษัท ก จำกัด' and rec['document']['BillAddress'].endswith('10150')


def test_branch_word_read_as_name_takes_api_name(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, '_fetch', lambda t: ('บริษัท ทานตะวันอุตสาหกรรม จำกัด (มหาชน)', None))
    pg = _vpage([('สำนักงานใหญ่', (40, 300, 600, 340), 0.95), ('x', (10, 2800, 20, 2810), 0.9)])
    rec = {'document': {'records': [{'Code': 'A', 'Name1': 'สำนักงานใหญ่', 'TaxNo': '0105516001101'}]}}
    E.enrich_records(rec, SCHEMA_111, TASK_111, [], pg)
    assert rec['document']['records'][0]['Name1'] == 'บริษัท ทานตะวันอุตสาหกรรม จำกัด (มหาชน)'


def test_shown_address_with_same_house_and_postcode_takes_api_address(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    api = '90 อาคารซีดับเบิ้ลยู ทาวเวอร์ ชั้น 21 ห้อง เอ 2102 ถนนรัชดาภิเษก แขวงห้วยขวาง เขตห้วยขวาง กรุงเทพมหานคร 10310'
    monkeypatch.setattr(E, '_fetch', lambda t: ('บริษัท มัลติเฟส คอร์เปอเรชั่น จำกัด', api))
    read = 'เลขที่ 90 อาคารชิลีบิสซู ทาวเวอร์ ชั้น 21 ห้อง 10 2102 ถนนรัชดาภิเษก แขวงห้วยขวาง เขตห้วยขวาง กรุงเทพมหานคร 10310'
    moved = '7 ถนนสุขุมวิท แขวงคลองตัน เขตคลองเตย กรุงเทพมหานคร 10110'
    pg = _vpage([('บริษัท มัลติเฟส คอร์เปอเรชั่น จำกัด', (40, 200, 600, 240), 0.95), (read, (40, 300, 900, 340), 0.95),
                 (moved, (40, 400, 900, 440), 0.95), ('x', (10, 2800, 20, 2810), 0.9)])
    recs = [{'Code': 'A', 'Name1': 'บริษัท มัลติเฟส คอร์เปอเรชั่น จำกัด', 'TaxNo': '0105516001101', 'Address': read},
            {'Code': 'B', 'Name1': 'บริษัท มัลติเฟส คอร์เปอเรชั่น จำกัด', 'TaxNo': '0105516001101', 'Address': moved}]
    E.enrich_records({'document': {'records': recs}}, SCHEMA_111, TASK_111, [], pg)
    assert recs[0]['Address'] == api and recs[1]['Address'] == moved   # another place printed: kept


API_PTT = {'registration': '0105516001101', 'legal_name': 'ปตท. บริหารธุรกิจค้าปลีก จำกัด', 'juristic_type': 'บริษัทจำกัด',
           'address': '1010 ถนนวิภาวดีรังสิต แขวงจตุจักร เขตจตุจักร กรุงเทพมหานคร 10900', 'phone': '02-7188189', 'email': 'a@b.co',
           'name_en': 'PTT RETAIL MANAGEMENT COMPANY LIMITED', 'former_names': ['คอนอโค (ประเทศไทย) จำกัด'],
           'vat': {'establishments': [
               {'branch_code': '00000', 'name': 'บริษัท ปตท. บริหารธุรกิจค้าปลีก จำกัด', 'address': 'เลขที่1010 ถนนวิภาวดีรังสิต', 'telephone': None},
               {'branch_code': '00005', 'name': 'สถานีบริการ ปตท. สาขาพิษณุโลก - โคกช้าง', 'address': 'เลขที่600/60 ถนนมิตรภาพ ตำบลในเมือง อำเภอเมืองพิษณุโลก พิษณุโลก 65000', 'telephone': '0'}]}}


def _ptt(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    monkeypatch.setattr(E, '_fetch', lambda t: E.parse(API_PTT))
    return E


def test_branch_takes_its_vat_address_and_contacts_fill_when_empty(tmp_path, monkeypatch):
    E = _ptt(tmp_path, monkeypatch)
    recs = [{'Code': 'A', 'Name1': None, 'TaxNo': '0105516001101/00005', 'Address': None, 'Telephone': None},
            {'Code': 'B', 'Name1': None, 'TaxNo': '0105516001101', 'Address': None, 'Telephone': None},
            {'Code': 'C', 'Name1': 'บริษัท ปตท. บริหารธุรกิจค้าปลีก จำกัด สาขาบางนา', 'TaxNo': '0105516001101', 'Address': None, 'Telephone': None}]
    E.enrich_records({'document': {'records': recs}}, SCHEMA_111, TASK_111, [])
    assert recs[0]['Address'].startswith('เลขที่600/60 ถนนมิตรภาพ') and recs[0]['Telephone'] is None  # branch '0' is no phone
    assert recs[1]['Address'].endswith('10900') and recs[1]['Telephone'] == '02-7188189'
    assert recs[2]['Address'].endswith('10900') and recs[2]['Telephone'] is None   # unlisted branch: HQ phone not used


def test_printed_name_of_another_company_takes_nothing(tmp_path, monkeypatch):
    E = _ptt(tmp_path, monkeypatch)
    recs = [{'Code': 'A', 'Name1': 'บริษัท เจพี ดี วิชั่น จำกัด', 'TaxNo': '0105516001101', 'Address': None, 'Telephone': None},
            {'Code': 'B', 'Name1': 'บริษัท คอนอโค (ประเทศไทย) จำกัด', 'TaxNo': '0105516001101', 'Address': None, 'Telephone': None},
            {'Code': 'C', 'Name1': 'PTT Retail Management Co., Ltd.', 'TaxNo': '0105516001101', 'Address': None, 'Telephone': None}]
    E.enrich_records({'document': {'records': recs}}, SCHEMA_111, TASK_111, [], _vpage(
        [(r['Name1'], (40, 100 + 60 * n, 900, 140 + 60 * n), 0.95) for n, r in enumerate(recs)] + [('x', (10, 2800, 20, 2810), 0.9)]))
    assert recs[0]['Address'] is None and recs[0]['Telephone'] is None              # another company: tax ID misread
    assert recs[1]['Address'].endswith('10900') and recs[1]['Name1'] == 'บริษัท คอนอโค (ประเทศไทย) จำกัด'  # earlier name kept
    assert recs[2]['Address'].endswith('10900')                                        # English name matches


def test_name_search_gives_tax_id_only_for_one_matching_company(tmp_path, monkeypatch):
    E = _ptt(tmp_path, monkeypatch)
    found = {'ปตท. บริหารธุรกิจค้าปลีก': [('0105516001101', 'บริษัท ปตท. บริหารธุรกิจค้าปลีก จำกัด'), ('0105537129565', 'บริษัท ปตท. บริหารธุรกิจค้าปลีกภาคใต้ จำกัด')],
             'ทวิน': [('0105516001101', 'บริษัท ทวิน เอ จำกัด'), ('0105537129565', 'บริษัท ทวิน บี จำกัด')]}
    monkeypatch.setattr(E, 'search', lambda n: next((v for k, v in found.items() if k in n), []))
    recs = [{'Code': 'A', 'Name1': 'บริษัท ปตท. บริหารธุรกิจค้าปลีก จำกัด', 'TaxNo': None, 'Address': None, 'Telephone': None},
            {'Code': 'B', 'Name1': 'บริษัท ทวิน จำกัด', 'TaxNo': None, 'Address': None},
            {'Code': 'C', 'Name1': 'นายสมชาย ใจดี', 'TaxNo': None, 'Address': None}]
    rec = {'document': {'records': recs}, 'assistant_message': None}
    E.enrich_records(rec, SCHEMA_111, TASK_111, [])
    assert recs[0]['TaxNo'] == '0105516001101' and recs[0]['Address'].endswith('10900') and recs[0]['Telephone'] == '02-7188189'
    assert recs[1]['TaxNo'] is None and recs[2]['TaxNo'] is None        # no single exact company / a person
    assert 'ฐานข้อมูลผู้ประกอบการ' in rec['assistant_message'] and 'ค้นชื่อ' in rec['assistant_message']


def test_debtor_phone_printed_in_issuer_header_is_replaced(tmp_path, monkeypatch):
    E = _ptt(tmp_path, monkeypatch)
    schema = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {
        k: {'anyOf': [{'type': 'string'}, {'type': 'null'}]} for k in ('Code', 'Name1', 'BillAddress', 'TaxNo', 'Telephone')}}}}
    pg = _vpage([('บริษัท ผู้ขาย จำกัด', (500, 40, 900, 70), 0.95), ('โทร./Tel : 0-2863-2217', (200, 130, 500, 160), 0.95),
                 ('ชื่อลูกค้า', (80, 300, 200, 330), 0.95), ('บริษัท ปตท. บริหารธุรกิจค้าปลีก จำกัด', (220, 300, 600, 330), 0.95)])
    rec = {'document': {'Code': None, 'Name1': 'บริษัท ปตท. บริหารธุรกิจค้าปลีก จำกัด', 'BillAddress': None, 'TaxNo': '0105516001101',
                        'Telephone': '0-2863-2217'}, 'assistant_message': 'อ่านได้ครบ'}
    E.enrich_records(rec, schema, '# 2.1.1 รายละเอียดลูกหนี้', [], pg)
    assert rec['document']['Telephone'] == '02-7188189'
    assert rec['assistant_message'].startswith('อ่านได้ครบ\n') and 'ผู้ออกเอกสาร' in rec['assistant_message']
    rec2 = {'document': dict(rec['document'], Telephone='0-2863-2217')}
    E.enrich_records(rec2, schema, '# 1.1.1 รายละเอียดเจ้าหนี้', [], pg)             # creditor: the header phone is theirs
    assert rec2['document']['Telephone'] == '0-2863-2217'


def test_person_type_filled_from_title_company_word_or_personal_id(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    recs = [{'Code': 'A', 'Name1': 'บริษํท ตวงทองออยล์ จ ำกัด สาขาที่ 00001', 'TaxNo': None, 'PersonType': None},
            {'Code': 'B', 'Name1': 'เจ.แพ็ค.ซัพพลาย', 'TaxNo': '3101800815976', 'PersonType': None},
            {'Code': 'C', 'Name1': 'นาย อ ำนวย ลันดา', 'TaxNo': None, 'PersonType': None},
            {'Code': 'D', 'Name1': 'เอกสารยกเลิก', 'TaxNo': None, 'PersonType': None},
            {'Code': 'E', 'Name1': 'บริษัท ก จำกัด', 'TaxNo': None, 'PersonType': '0'}]
    E.enrich_records({'document': {'records': recs}}, SCHEMA_111, TASK_111, [])
    assert recs[0]['Name1'] == 'บริษัท ตวงทองออยล์ จำกัด สาขาที่ 00001'
    assert [r['PersonType'] for r in recs] == ['1', '0', '0', None, '0']   # a read value is kept


def test_invoice_buyer_address_that_is_the_issuers_or_partial_takes_api_address(tmp_path, monkeypatch):
    from app import v2_entrepreneur as E
    monkeypatch.setenv('V2_REGISTRY_DB', str(tmp_path / 'c.sqlite'))
    monkeypatch.setenv('ENTREPRENEUR_API_KEY', 'k')
    api = '654 ถนนเพชรเกษม แขวงวัดท่าพระ เขตบางกอกใหญ่ กรุงเทพมหานคร 10600'
    monkeypatch.setattr(E, '_fetch', lambda t: ('บริษัท พงษ์จิตต์ จำกัด', api))
    pg = _vpage([('บริษัท พงษ์ศิริบรรจุภัณฑ์ จำกัด', (500, 40, 900, 70), 0.95),
                 ('205 ซอยท่าข้าม 8 แขวงแสมดำ เขตบางขุนเทียน กรุงเทพฯ 10150', (400, 80, 990, 110), 0.95),
                 ('ชื่อลูกค้า', (40, 300, 160, 340), 0.9), ('บริษัท พงษ์จิตต์ จำกัด', (200, 300, 600, 340), 0.95),
                 ('แขวงวัดท่าพระ เขตบางกอกใหญ่ กรุงเทพฯ 10600', (200, 350, 600, 390), 0.9),
                 ('เลขประจำตัวผู้เสียภาษี 0105516001101', (200, 400, 900, 440), 0.95)])
    for read in ('205 ซอยท่าช้าง 8 แขวงแสนสุข เขตบางซื่อ กรุงเทพฯ 10150', 'แขวงวัดท่าพระ เขตบางกอกใหญ่ กรุงเทพฯ 10600'):
        rec = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์จิตต์ จำกัด', 'buyer_address': read}}
        R.fill('k', rec, [], pg)
        assert rec['document']['buyer_address'] == api, read
    seller = {'document': {'buyer_tax_id': '0105516001101', 'buyer_name': 'บริษัท พงษ์ศิริบรรจุภัณฑ์ จำกัด', 'buyer_address': None}}
    R.fill('k', seller, [], pg)
    assert seller['document']['buyer_address'] is None       # another printed company: the ID is not theirs


def test_placeholder_phone_is_no_number():
    from app.v2_entrepreneur import _phone
    assert _phone('999999999') is None and _phone('0') is None and _phone('02-7188189') == '02-7188189'
