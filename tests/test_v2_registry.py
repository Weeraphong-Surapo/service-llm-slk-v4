from test_v2_validate_exceptions import _vpage

from app import v2_registry as R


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
