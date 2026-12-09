"""Layout reconstruction from OCR blocks: rows by Y, table columns by X, header/table/footer zones.

Nothing here knows a bank, a vendor or a fixed coordinate. Columns come from the table's own header
row (common column words in Thai and English) and positions are normalised to the page size, so a
table that continues on the next page without a header reuses the previous page's columns.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from statistics import median

# Column words found in invoice, receipt and statement headers. Detection only, never output keys.
HEADER_WORDS = (
    'ลำดับ', 'no.', 'item', 'รายการ', 'รายละเอียด', 'description', 'particulars', 'คำอธิบาย', 'details',
    'จำนวน', 'qty', 'quantity', 'หน่วย', 'unit', 'ราคาต่อหน่วย', 'ราคา/หน่วย', 'unitprice', 'price', 'ราคา',
    'จำนวนเงิน', 'amount', 'มูลค่า', 'ส่วนลด', 'discount', 'วันที่', 'date', 'เวลา', 'time',
    'ถอน', 'withdrawal', 'debit', 'ลูกหนี้', 'ฝาก', 'deposit', 'credit', 'เจ้าหนี้', 'คงเหลือ', 'balance',
    'รหัส', 'code', 'ช่องทาง', 'channel', 'เช็ค', 'cheque', 'ภาษี', 'สาขา', 'branch', 'บาท', 'baht',
    'ref', 'อ้างอิง', 'total', 'รวม')
# Row words that close an item table (totals area). Statements end at the page footer instead.
FOOTER_WORDS = ('รวมเงิน', 'รวมจำนวนเงิน', 'รวมเป็นเงิน', 'ยอดรวม', 'subtotal', 'sub total', 'totalamount', 'total amount',
                'ภาษีมูลค่าเพิ่ม', 'vat', 'grandtotal', 'grand total', 'จำนวนเงินรวมทั้งสิ้น', 'รวมทั้งสิ้น',
                'ส่วนลด', 'discount', 'หมายเหตุ', 'remark', 'ผิด ตก', 'e. & o.e', 'e.&o.e')
MONEY = re.compile(r'(?<![\d.])-?\d{1,3}(?:,\d{3})*(?:\.\d{1,4})?(?![\d])|(?<![\d.])-?\d+\.\d{2}(?![\d])')
DATE = re.compile(r'\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b')


def fold(s):
    return ''.join(unicodedata.normalize('NFKC', s).casefold().split())


def _header_hits(text):
    t = fold(text)
    return sum(1 for w in HEADER_WORDS if fold(w) in t)


def is_numeric(text):
    t = text.strip().replace(' ', '')
    return bool(t) and bool(re.fullmatch(r'[-(]?[\d,]+(?:\.\d+)?[)%]?(?:บาท|thb)?', t, re.I))


@dataclass
class Row:
    blocks: list
    y0: float
    y1: float

    @property
    def text(self):
        return '  '.join(b.text for b in self.blocks)


@dataclass
class Column:
    label: str
    x0: float  # normalised 0..1
    x1: float


@dataclass
class TableRow:
    cells: dict  # column index -> list of OCRBlock
    rows: list   # page Row objects merged into this table row

    def cell_text(self, i):
        return ' '.join(b.text for b in self.cells.get(i, []))

    @property
    def blocks(self):
        return [b for c in sorted(self.cells) for b in self.cells[c]]


@dataclass
class Table:
    columns: list
    rows: list = field(default_factory=list)
    header_rows: list = field(default_factory=list)
    continued: bool = False  # columns inherited from the previous page


@dataclass
class Layout:
    page: int
    width: int
    height: int
    rows: list
    tables: list
    zones: dict  # row index -> 'header' | 'table' | 'footer'

    def text(self, max_chars=14000):
        """Compact reading-order text for the schema mapper: free rows, then tables as cells."""
        out, done = [f'PAGE {self.page}'], set()
        for ri, row in enumerate(self.rows):
            if ri in done:
                continue
            t = next((t for t in self.tables if any(row is r for tr in t.rows for r in tr.rows) or any(row is h for h in t.header_rows)), None)
            if t is None:
                # Horizontal position (0..1) of each block lets the mapper pair a label with the value beside
                # or below it, and tell a left box (customer) from a right box (document number, date).
                out.append(' | '.join(f'[{b.bbox[0] / self.width:.2f}] {b.text}' for b in row.blocks)); continue
            for r in t.header_rows + [r for tr in t.rows for r in tr.rows]:
                done.add(next(i for i, x in enumerate(self.rows) if x is r))
            labels = ' | '.join(f'c{i + 1}={c.label}' for i, c in enumerate(t.columns))
            out.append(f'TABLE columns{" (continued from previous page)" if t.continued else ""}: {labels}')
            for n, tr in enumerate(t.rows, 1):
                cells = ' | '.join(f'c{i + 1}={tr.cell_text(i)}' for i in range(len(t.columns)) if tr.cells.get(i))
                out.append(f'row {n}: {cells}')
            out.append('END TABLE')
        text = '\n'.join(out)
        return text if len(text) <= max_chars else text[:max_chars] + '\n[truncated]'


def group_rows(blocks):
    """Rows by vertical centre: a block joins the row whose median centre is within half a line of its own.

    Comparing centres (not accumulated spans) keeps tight lines apart when one tall block spans two.
    """
    rows = []
    for b in sorted(blocks, key=lambda b: (b.bbox[1] + b.bbox[3]) / 2):
        cy = (b.bbox[1] + b.bbox[3]) / 2; h = max(1.0, b.bbox[3] - b.bbox[1]); best = None; dist = None
        for r in rows[-8:]:
            rc = median((x.bbox[1] + x.bbox[3]) / 2 for x in r.blocks)
            rh = median(x.bbox[3] - x.bbox[1] for x in r.blocks)
            d = abs(cy - rc)
            if d < 0.5 * min(h, rh) and (dist is None or d < dist):
                best, dist = r, d
        if best is None:
            rows.append(Row([b], b.bbox[1], b.bbox[3]))
        else:
            best.blocks.append(b); best.y0 = min(best.y0, b.bbox[1]); best.y1 = max(best.y1, b.bbox[3])
    for r in rows:
        r.blocks.sort(key=lambda b: b.bbox[0])
    rows.sort(key=lambda r: (r.y0 + r.y1) / 2)
    return rows


def _header_index(rows):
    """Index of the best table header row, or None: >=3 column words in >=3 separate blocks."""
    best, score = None, 0
    for i, r in enumerate(rows):
        hits = [b for b in r.blocks if _header_hits(b.text)]
        s = len(hits)
        if s >= 3 and s > score:
            best, score = i, s
    return best


def _columns(rows, hi, width):
    """Columns from the header row plus an adjacent stacked header line (Thai over English)."""
    header = [rows[hi]]
    line_h = median([b.bbox[3] - b.bbox[1] for b in rows[hi].blocks])
    for j in (hi - 1, hi + 1):
        if not 0 <= j < len(rows) or abs((rows[j].y0 + rows[j].y1) / 2 - (rows[hi].y0 + rows[hi].y1) / 2) > 1.8 * line_h:
            continue
        hits = sum(1 for b in rows[j].blocks if _header_hits(b.text))
        # A stacked label line (Thai over English) is made of column words only.
        if hits >= 2 and hits >= 0.7 * len(rows[j].blocks) and not any(re.search(r'\d{3}', b.text) for b in rows[j].blocks):
            header.append(rows[j])
    spans = []
    for b in sorted((b for r in header for b in r.blocks), key=lambda b: b.bbox[0]):
        x0, x1 = b.bbox[0] / width, b.bbox[2] / width
        for s in spans:  # stacked labels of one column overlap in x
            if min(x1, s[1]) - max(x0, s[0]) > 0.3 * min(x1 - x0, s[1] - s[0]):
                s[0], s[1] = min(s[0], x0), max(s[1], x1); s[2].append(b.text); break
        else:
            spans.append([x0, x1, [b.text]])
    spans.sort()
    cols = []
    for i, (x0, x1, labels) in enumerate(spans):
        left = 0.0 if i == 0 else (spans[i - 1][1] + x0) / 2
        right = 1.0 if i == len(spans) - 1 else (x1 + spans[i + 1][0]) / 2
        cols.append(Column(' '.join(labels), left, right))
    return cols, header


def _assign(block, cols, width):
    x0, x1 = block.bbox[0] / width, block.bbox[2] / width
    ov = [min(x1, c.x1) - max(x0, c.x0) for c in cols]
    i = max(range(len(cols)), key=lambda k: ov[k])
    if ov[i] > 0:
        return i
    cx = (x0 + x1) / 2
    return min(range(len(cols)), key=lambda k: min(abs(cx - cols[k].x0), abs(cx - cols[k].x1)))


def _split_across_columns(block, cols, width):
    """OCR sometimes joins neighbouring cells into one block ("…พร้อมนำเข้า 1 งาน"). Only trailing values
    (a number, optionally followed by a short unit word) may move to a later column; words stay in the
    first column the block covers. Positions are estimated from spacing characters (Thai marks have no width)."""
    x0, x1 = block.bbox[0], block.bbox[2]
    spanned = [i for i, c in enumerate(cols) if min(x1 / width, c.x1) - max(x0 / width, c.x0) > 0.15 * (x1 - x0) / width]
    tokens = list(re.finditer(r'\S+', block.text))
    if len(spanned) < 2 or len(tokens) < 2:
        return [block]
    weight = [0 if unicodedata.category(ch) == 'Mn' else 1 for ch in block.text]
    total = sum(weight) or 1
    def x_at(i):
        return x0 + (x1 - x0) * sum(weight[:i]) / total
    groups, k = [], len(tokens) - 1
    while k >= 1:  # trailing values, right to left
        t = tokens[k].group()
        if re.fullmatch(r'[\d,.]+%?', t):
            groups.insert(0, (k, k)); k -= 1
        elif len(t) <= 6 and not re.search(r'\d', t) and k >= 1 and re.fullmatch(r'[\d,.]+', tokens[k - 1].group()):
            groups.insert(0, (k - 1, k)); k -= 2
        else:
            break
    parts = [[spanned[0], 0, tokens[k].end() if groups else len(block.text)]]
    if not groups:
        return [block]
    for a, b in groups:
        cx = (x_at(tokens[a].start()) + x_at(tokens[b].end())) / 2 / width
        col = next((i for i, c in enumerate(cols) if c.x0 <= cx < c.x1), spanned[-1])
        if col == parts[-1][0]:
            parts[-1][2] = tokens[b].end()
        else:
            parts.append([col, tokens[a].start(), tokens[b].end()])
    if len(parts) < 2:
        return [block]
    return [type(block)(f'{block.id}.{n + 1}', block.text[a:b].strip(), (x_at(a), block.bbox[1], x_at(b), block.bbox[3]),
                        block.confidence, block.source) for n, (col, a, b) in enumerate(parts)]


def _is_footer(row):
    t = fold(row.text)
    return any(fold(w) in t for w in FOOTER_WORDS)


def _starts_record(cells, cols):
    """A table row starts a new record when an index, date, quantity or money column has a value."""
    for i, blocks in cells.items():
        text = ' '.join(b.text for b in blocks)
        label = fold(cols[i].label)
        if DATE.search(text) and any(w in label for w in ('วันที่', 'date')):
            return True
        if is_numeric(text) or MONEY.fullmatch(text.strip().replace(' ', '') or 'x'):
            if not any(w in label for w in ('รายการ', 'description', 'รายละเอียด', 'คำอธิบาย', 'particulars')):
                return True
        if re.match(r'^\d+(?:\.\d+)?\s*\S{1,6}$', text.strip()) and any(w in label for w in ('จำนวน', 'qty', 'quantity')):
            return True
    return False


def parse(page, prev_columns=None):
    """Layout for one OCRPage. prev_columns: columns of a table that may continue from the previous page."""
    rows = group_rows(page.blocks)
    zones = {i: 'header' for i in range(len(rows))}
    tables = []
    if not rows:
        return Layout(page.page, page.width, page.height, rows, tables, zones)
    hi = _header_index(rows)
    if hi is not None:
        cols, header = _columns(rows, hi, page.width)
        table = Table(cols, header_rows=header)
        start = max(rows.index(r) for r in header) + 1
    elif prev_columns:
        table = Table(prev_columns, continued=True)
        start = next((i for i, r in enumerate(rows) if sum(1 for b in r.blocks if is_numeric(b.text)) >= 2), None)
        if start is None:
            return Layout(page.page, page.width, page.height, rows, tables, zones)
    else:
        return Layout(page.page, page.width, page.height, rows, tables, zones)
    if len(table.columns) < 2:
        return Layout(page.page, page.width, page.height, rows, tables, zones)
    heights = [r.y1 - r.y0 for r in rows]; line_h = median(heights) if heights else 10
    last_y = rows[start - 1].y1 if start else rows[0].y0
    for i in range(start, len(rows)):
        r = rows[i]
        if _is_footer(r) or r.y0 - last_y > 6 * line_h:
            break
        cells = {}
        for whole in r.blocks:
            for b in _split_across_columns(whole, table.columns, page.width):
                cells.setdefault(_assign(b, table.columns, page.width), []).append(b)
        if table.rows and not _starts_record(cells, table.columns):
            prev = table.rows[-1]  # wrapped description line: belongs to the previous record
            for c, bs in cells.items():
                prev.cells.setdefault(c, []).extend(bs)
            prev.rows.append(r)
        else:
            table.rows.append(TableRow(cells, [r]))
        zones[i] = 'table'; last_y = r.y1
    for i in range(len(rows)):
        if zones[i] == 'header' and table.rows and rows[i].y0 >= table.rows[-1].rows[-1].y1:
            zones[i] = 'footer'
    for r in table.header_rows:
        zones[rows.index(r)] = 'table'
    if table.rows:
        tables.append(table)
    return Layout(page.page, page.width, page.height, rows, tables, zones)
