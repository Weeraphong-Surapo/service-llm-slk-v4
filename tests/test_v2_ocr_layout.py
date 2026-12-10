import io

import pymupdf
from PIL import Image

from app import v2_layout as L
from app import v2_ocr as O


def blk(i, text, x0, y0, x1, y1, conf=0.95):
    return O.OCRBlock(f'b{i}', text, (x0, y0, x1, y1), conf, 'paddleocr')


def page(blocks, w=1000, h=1400):
    return O.OCRPage(1, w, h, 300, b'', blocks)


def test_text_layer_pdf_is_read_without_ocr(monkeypatch):
    doc = pymupdf.open(); p = doc.new_page()
    p.insert_text((50, 60), 'Invoice No: INV-2026-001'); p.insert_text((400, 60), 'Date: 01/02/2026')
    p.insert_text((50, 100), 'Grand total: 1,070.00')
    raw = doc.tobytes()
    monkeypatch.setattr(O, 'provider', lambda name=None: (_ for _ in ()).throw(AssertionError('no OCR for a text PDF')))
    pages = list(O.read_pages(raw, dpi=150))
    assert len(pages) == 1 and pages[0].source == 'text_layer'
    texts = [b.text for b in pages[0].blocks]
    assert 'Invoice No: INV-2026-001' in texts and 'Date: 01/02/2026' in texts  # column gap splits the line
    b = next(b for b in pages[0].blocks if b.text.startswith('Grand'))
    assert b.confidence == 1.0 and b.bbox[0] > 90 and pages[0].width > 1000  # pixel coords at 150 dpi


def test_scan_without_text_layer_goes_to_ocr(monkeypatch):
    doc = pymupdf.open(); p = doc.new_page()
    im = Image.new('RGB', (600, 800), 'white'); buf = io.BytesIO(); im.save(buf, format='PNG')
    p.insert_image(p.rect, stream=buf.getvalue())

    class Fake:
        name = 'paddleocr'
        def read(self, image):
            return [('IV690230', (10, 10, 100, 30), 0.88, None)]
    monkeypatch.setattr(O, 'provider', lambda name=None: Fake())
    pages = list(O.read_pages(doc.tobytes(), dpi=100))
    assert pages[0].source == 'paddleocr' and pages[0].blocks[0].text == 'IV690230' and pages[0].blocks[0].confidence == 0.88


def test_paddle_failure_falls_back_to_tesseract(monkeypatch):
    class Broken:
        name = 'paddleocr'
        def read(self, image):
            raise O.OCRUnavailable('no cuda')

    class Tess:
        name = 'tesseract'
        def read(self, image):
            return [('hello', (0, 0, 10, 10), None, None)]
    monkeypatch.setattr(O, 'provider', lambda name=None: Tess() if name == 'tesseract' else Broken())
    im = Image.new('RGB', (200, 200), 'white'); buf = io.BytesIO(); im.save(buf, format='PNG')
    pg = next(O.read_pages(buf.getvalue()))
    assert pg.source == 'tesseract' and any(w.startswith('ocr_engine_fallback') for w in pg.warnings)


def test_skew_estimate_uses_long_lines_only():
    polys = [[(0, 0), (400, 14), (400, 40), (0, 26)]] * 10 + [[(0, 0), (50, 30), (50, 50), (0, 20)]] * 5
    assert 1.9 < O._skew_degrees(polys) < 2.1
    assert O._skew_degrees(polys[:3]) == 0.0


def test_crop_upscales_small_regions():
    im = Image.new('RGB', (1000, 1000), 'white'); buf = io.BytesIO(); im.save(buf, format='PNG')
    pg = O.OCRPage(1, 1000, 1000, 300, buf.getvalue())
    out = Image.open(io.BytesIO(O.crop(pg, (100, 100, 160, 120))))
    assert max(out.size) >= 400


def invoice_blocks():
    b = [blk(1, 'เลขที่', 700, 100, 760, 130), blk(2, 'IV690230', 780, 100, 900, 130),
         blk(3, 'ลำดับ', 40, 300, 90, 330), blk(4, 'รายการ', 300, 300, 380, 330), blk(5, 'จำนวน', 560, 300, 620, 330),
         blk(6, 'ราคาต่อหน่วย', 660, 300, 780, 330), blk(7, 'จำนวนเงิน', 840, 300, 950, 330),
         blk(8, 'NO.', 45, 335, 85, 360), blk(9, 'DESCRIPTION', 280, 335, 400, 360), blk(10, 'QUANTITY', 550, 335, 630, 360),
         blk(11, 'UNIT PRICE', 670, 335, 770, 360), blk(12, 'AMOUNT', 860, 335, 940, 360),
         blk(13, '1', 55, 400, 65, 430), blk(14, 'งานย้ายเครื่องจักร', 120, 400, 420, 430), blk(15, '1 งาน', 565, 400, 615, 430),
         blk(16, '10,000.00', 680, 400, 780, 430), blk(17, '120,000.00', 850, 400, 950, 430),
         blk(18, 'ที่ตั้งภายในไลน์ผลิต', 120, 440, 400, 470),
         blk(19, '2', 55, 500, 65, 530), blk(20, 'งานบริการรถเครน', 120, 500, 380, 530), blk(21, '1 งาน', 565, 500, 615, 530),
         blk(22, '17,000.00', 680, 500, 780, 530), blk(23, '51,000.00', 860, 500, 950, 530),
         blk(24, 'รวมจำนวนเงิน TOTAL AMOUNT', 560, 900, 800, 930), blk(25, '171,000.00', 840, 900, 950, 930)]
    return b


def test_layout_table_columns_rows_and_wrapped_description():
    lay = L.parse(page(invoice_blocks()))
    assert len(lay.tables) == 1
    t = lay.tables[0]
    assert len(t.columns) == 5 and 'QUANTITY' in t.columns[2].label and 'จำนวน' in t.columns[2].label
    assert len(t.rows) == 2  # the wrapped line joins row 1, the totals row ends the table
    assert 'ที่ตั้งภายในไลน์ผลิต' in t.rows[0].cell_text(1) and t.rows[0].cell_text(4) == '120,000.00'
    text = lay.text()
    assert 'row 2: c1=2 | c2=งานบริการรถเครน | c3=1 งาน | c4=17,000.00 | c5=51,000.00' in text
    assert '[0.56] รวมจำนวนเงิน TOTAL AMOUNT | [0.84] 171,000.00' in text and '[0.78] IV690230' in text


def test_layout_continues_table_on_next_page_without_header():
    first = L.parse(page(invoice_blocks()))
    nxt = page([blk(1, '3', 55, 100, 65, 130), blk(2, 'ค่าขนส่ง', 120, 100, 300, 130), blk(3, '1 งาน', 565, 100, 615, 130),
                blk(4, '500.00', 700, 100, 780, 130), blk(5, '500.00', 880, 100, 950, 130)])
    lay = L.parse(nxt, first.tables[0].columns)
    assert lay.tables and lay.tables[0].continued and lay.tables[0].rows[0].cell_text(4) == '500.00'


def test_rows_do_not_merge_tight_lines():
    rows = L.group_rows([blk(1, 'a', 0, 100, 50, 120), blk(2, 'b', 100, 103, 150, 123), blk(3, 'c', 0, 124, 50, 144)])
    assert [len(r.blocks) for r in rows] == [2, 1]


def test_block_spanning_description_and_quantity_is_split():
    b = invoice_blocks()
    b[13] = blk(14, 'งานย้ายเครื่องจักร จำนวน 12 ตู้ พร้อมนำเข้า 1 งาน', 120, 400, 620, 430)
    del b[14]
    t = L.parse(page(b)).tables[0]
    assert t.rows[0].cell_text(2) == '1 งาน' and '12 ตู้' in t.rows[0].cell_text(1)


def test_thai_text_layer_with_displaced_marks_is_not_trusted():
    # Base-14 fonts cannot draw these code points, so the check is tested on the text itself.
    assert O.PUA.search('เลขที\u02e0 IV2026') and O.PUA.search('\uf70a') and not O.PUA.search('เลขที่ IV2026')


def test_paddle_runtime_error_becomes_fallback(monkeypatch):
    p = O.PaddleProvider()

    class Boom:
        def predict(self, im):
            raise MemoryError('ResourceExhaustedError')
    p._ocr = Boom()
    import pytest
    with pytest.raises(O.OCRUnavailable):
        p.read(Image.new('RGB', (50, 50), 'white'))
    assert p.error is None  # not permanent: the next page tries Paddle again


def test_large_point_size_scan_renders_at_scan_resolution():
    from app import invoice_v2 as v
    doc = pymupdf.open(); p = doc.new_page(width=1900, height=2780)    # an A4 scan saved at 1 pt per pixel
    im = Image.new('RGB', (1898, 2777), 'white'); buf = io.BytesIO(); im.save(buf, format='PNG')
    p.insert_image(p.rect, stream=buf.getvalue()); raw = doc.tobytes()
    png = next(v.images(raw))
    w, h = Image.open(io.BytesIO(png)).size
    assert abs(w - 1900) <= 2 and abs(h - 2780) <= 2      # the scan's own resolution, not upscaled
    assert next(O.page_sources(raw))[1].size == (w, h)
    big = pymupdf.open(); big.new_page(width=8000, height=11000)      # no image: capped at 14 MP
    w, h = Image.open(io.BytesIO(next(v.images(big.tobytes())))).size
    assert w * h <= 14_000_000 and max(w, h) > 4000
    a4 = pymupdf.open(); a4.new_page()                                 # an ordinary page keeps 250 dpi
    assert Image.open(io.BytesIO(next(v.images(a4.tobytes())))).size == (2066, 2924)
