from app import v2_ocr as O
from app.v2_verify import docno_box, refill_document_number


def _vpage(lines, width, height):
    return O.OCRPage(1, width, height, 300, b'', [O.OCRBlock(f'b{i}', t, bb, c, 'paddleocr') for i, (t, bb, c) in enumerate(lines, 1)])


# Faint carbon copy: the number cell holds a misread OCR block, the seller's tax id sits in the box above it.
CELL_PAGE = [('บริษัท พงษ์เจริญศิลป์ บรรจุภัณฑ์ จำกัด', (100, 40, 700, 80), 0.95),
             ('0105535055271', (1500, 330, 1900, 380), 0.95),
             ('เลขที่', (1500, 420, 1600, 460), 0.9),
             ('IVE47100M', (1650, 430, 1900, 470), 0.5),
             ('NO.', (1500, 465, 1560, 500), 0.9),
             ('วันที่', (1500, 520, 1600, 560), 0.9),
             ('No.', (60, 900, 120, 930), 0.9)]


def _reader(answer, asked):
    def read(block, what, bbox=None, schema=None):
        asked.append(bbox)
        return answer
    return read


def _rec():
    return {'document': {'doc_no': None, 'tax_no': None}}


def test_cell_box_is_the_label_row_and_skips_the_table_header_no():
    page = _vpage(CELL_PAGE, width=2000, height=2900)
    box = docno_box(page)
    assert box and box[0] < 1500 and box[2] == 2000 and box[1] > 330 and box[3] < 540


def test_cell_box_is_none_without_a_label():
    assert docno_box(_vpage(CELL_PAGE[:2], width=2000, height=2900)) is None


def test_cell_read_close_to_ocr_block_is_accepted():
    page, rec, asked, ch = _vpage(CELL_PAGE, width=2000, height=2900), _rec(), [], []
    refill_document_number(rec, page, [], ch, _reader({'number': 'TVB4710011'}, asked), '')
    assert rec['document']['doc_no'] == 'TVB4710011' and len(asked) == 1
    assert ch[0]['reason'] == 'document_number_crop_reread_empty'


def test_seller_tax_id_from_the_cell_is_rejected_and_the_wide_crop_is_tried():
    page, rec, asked, ch = _vpage(CELL_PAGE, width=2000, height=2900), _rec(), [], []
    refill_document_number(rec, page, [], ch, _reader({'number': '0105535055271', 'book_no': None}, asked), '')
    assert rec['document']['doc_no'] is None and ch == [] and len(asked) == 2


def test_reading_far_from_any_ocr_block_in_the_cell_is_rejected():
    page, rec, asked, ch = _vpage(CELL_PAGE, width=2000, height=2900), _rec(), [], []
    refill_document_number(rec, page, [], ch, _reader({'number': 'IVB9999999'}, asked), '')
    assert rec['document']['doc_no'] is None and ch == []


def test_short_value_never_matches_loosely():
    page, rec, ch = _vpage(CELL_PAGE, width=2000, height=2900), _rec(), []
    refill_document_number(rec, page, [], ch, _reader({'number': 'IV47'}, []), '')
    assert rec['document']['doc_no'] is None


def _page_with(ocr_text, conf):
    lines = [x for x in CELL_PAGE if x[0] != 'IVE47100M']
    lines.insert(3, (ocr_text, (1650, 430, 1900, 470), conf))
    return _vpage(lines, width=2000, height=2900)


def test_digit_conflict_takes_a_confident_ocr_reading():
    # The VLM read a 4 as 1 (IVB-1710004); OCR read the cell as IVB4710004 with confidence 0.89.
    page, rec, ch = _page_with('IVB4710004', 0.89), _rec(), []
    refill_document_number(rec, page, [], ch, _reader({'number': 'IVB-1710004'}, []), '')
    assert rec['document']['doc_no'] == 'IVB4710004'


def test_digit_conflict_with_unsure_ocr_leaves_the_field_empty():
    page, rec, ch = _page_with('IVB4710004', 0.6), _rec(), []
    refill_document_number(rec, page, [], ch, _reader({'number': 'IVB-1710004'}, []), '')
    assert rec['document']['doc_no'] is None and ch == []


def test_agreeing_reading_and_faint_print_with_other_length_keep_the_vlm_value():
    page, rec = _page_with('IVB4710004', 0.89), _rec()
    refill_document_number(rec, page, [], [], _reader({'number': 'IVB-4710004'}, []), '')
    assert rec['document']['doc_no'] == 'IVB-4710004'
    page, rec = _page_with('IVB-710008', 0.7), _rec()          # OCR dropped a digit: different length, so the VLM stands
    refill_document_number(rec, page, [], [], _reader({'number': 'TVB-4710008'}, []), '')
    assert rec['document']['doc_no'] == 'TVB-4710008'
