import os

import pymupdf
import pytest

from app import v2_ocr as O
from app import v2_register as R

FONT = os.getenv('V2_TEST_THAI_FONT', '/usr/share/fonts/truetype/thai-tlwg/Garuda.ttf')
thai_font = pytest.mark.skipif(not os.path.exists(FONT), reason='needs a Thai TTF (set V2_TEST_THAI_FONT)')


def _page(rows, header=('รหัสเจ้าหนี้', 'ชื่อเจ้าหนี้', 'ที่อยู่', 'โทรศัพท์'), xs=(16, 107, 366, 727), hx=None, double=False):
    doc = pymupdf.open(); p = doc.new_page(width=842, height=595)
    font = dict(fontfile=FONT, fontname='th')
    def put(x, y, t):
        for _ in range(2 if double else 1):
            p.insert_text((x, y), t, fontsize=7, **font)
    put(338, 20, 'บจก.ทดสอบ บรรจุภัณฑ์'); put(14, 45, 'Title : รายงานรายละเอียดเจ้าหนี้')
    for x, h in zip(hx or xs, header):
        put(x, 105, h)
    y = 128
    for r in rows:
        for x, v in zip(xs, r):
            if v:
                put(x, y, v)
        put(825, y, '0')
        y += 19
    put(300, y + 20, '*** [ NEXT PAGE 2 ] ***')
    return doc


def test_legacy_thai_font_digits_and_tone_marks_are_repaired():
    assert O.repair_legacy_thai('ŜŜş ถนนบอนด์สตรีท řřřŚŘ') == '447 ถนนบอนด์สตรีท 11120'
    assert O.repair_legacy_thai('รายละเอียดเจ้าหนีÊ ชืÉอ') == 'รายละเอียดเจ้าหนี้ ชื่อ'
    assert O.repair_legacy_thai('Śtraße') == 'Śtraße'  # no Thai letters: untouched


@thai_font
def test_register_rows_are_read_by_column():
    doc = _page([('บ0000002', 'บริษัท บีทูเอส จำกัด (มหาชน)', '447 ถนนบอนด์สตรีท จ.นนทบุรี 11120', None),
                 ('0105537143215/00005', 'บริษัท ออฟฟิศ คลับ (ไทย) จำกัด', '.', '02-4640025'),
                 ('ป0000001', 'นายประเสริฐ อิ่มในเมือง', '52 หมู่ 8 ต.โบสถ์', None)])
    rows = R.parse_page(doc[0])
    assert [r['code'] for r in rows] == ['บ0000002', '0105537143215/00005', 'ป0000001']
    assert rows[0]['name'] == 'บริษัท บีทูเอส จำกัด (มหาชน)' and rows[0]['addr'].startswith('447')
    assert rows[1]['addr'] is None and rows[1]['tel'] == '02-4640025'
    assert all(r['tax'] is None for r in rows)  # no tax-id column: never filled from the code
    assert R.person_type(rows[2]['name']) == '0' and R.person_type(rows[0]['name']) == '1'


@thai_font
def test_centred_headers_and_tax_column():
    doc = _page([('0107536001401', 'ธนาคารธนชาต', '900 ถ.เพลินจิต', '0107536001401'),
                 ('น0000004', 'นิตยสารจักรวาลตำรวจ', '.', 'น0000004'),
                 ('0113537003357', 'หจก. ธาตุทอง', '987 ถ.บางขุนเทียน', '0113537003357')],
                header=('รหัสเจ้าหนี้', 'ชื่อเจ้าหนี้', 'ที่อยู่', 'เลขประจำตัวผู้เสียภาษีอากร'), xs=(23, 122, 250, 504), hx=(56, 171, 369, 507))
    rows = R.parse_page(doc[0])
    assert [r['tax'] for r in rows] == ['0107536001401', None, '0113537003357']
    assert rows[0]['name'] == 'ธนาคารธนชาต' and rows[2]['addr'] == '987 ถ.บางขุนเทียน'


def test_apply_replaces_records_and_keeps_schema_keys():
    schema = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {'records': {'type': 'array', 'items': {
        'type': 'object', 'properties': {k: {} for k in ('Code', 'Name1', 'TaxNo', 'Address', 'Telephone', 'AccountCode', 'PersonType')}}}}}}}
    rec = {'document': {'records': []}, 'assistant_message': None}
    rows = [{'code': 'ป0000001', 'name': 'นายประเสริฐ อิ่มในเมือง', 'addr': None, 'tel': None, 'acct': None, 'tax': None}]
    ch = R.apply(rec, rows, schema, 'PersonType: คืน "0" = บุคคลธรรมดา หรือ "1" = นิติบุคคล')
    assert ch and rec['document']['records'] == [{'Code': 'ป0000001', 'Name1': 'นายประเสริฐ อิ่มในเมือง', 'TaxNo': None, 'Address': None,
                                                  'Telephone': None, 'AccountCode': None, 'PersonType': '0'}]
    flat = {'type': 'object', 'properties': {'document': {'type': 'object', 'properties': {'Code': {}, 'Name1': {}}}}}
    assert R.apply({'document': {}}, rows, flat, '') == []  # one-record schema: the VLM result stands


def test_invoice_page_is_not_a_register():
    doc = pymupdf.open(); p = doc.new_page()
    p.insert_text((50, 60), 'Invoice No: INV-2026-001 Customer code: C001 Name: ACME')
    assert R.parse_page(p) is None


@thai_font
def test_aligned_second_word_of_the_address_is_not_a_column():
    # Many addresses start with a number of the same width, so their second word lines up on its own x.
    rows = [(f'S{i:07d}', f'บริษัท ทดสอบ{i} จำกัด', '1/1 หมู่ 6 ถนนพระราม 2', None) for i in range(6)]
    got = R.parse_page(_page(rows)[0])
    assert [r['addr'] for r in got] == ['1/1 หมู่ 6 ถนนพระราม 2'] * 6 and all(r['tel'] is None for r in got)
