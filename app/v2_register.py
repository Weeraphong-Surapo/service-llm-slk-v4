"""Creditor/debtor register reports (e.g. 1.1.1 รายละเอียดเจ้าหนี้) read from the PDF text layer.

Accounting programs print these reports as text PDFs: one party per row under a header row such as
รหัสเจ้าหนี้ | ชื่อเจ้าหนี้ | ที่อยู่ | โทรศัพท์. The text layer holds the exact printed characters, so the rows
are rebuilt column by column instead of trusting the VLM's reading of a small, dense table (which drops rows,
misspells Thai names and shifts the address into the tax-id column).

Only pages with a usable text layer and a recognised header row are handled; anything else returns None and the
VLM result stands."""
import re
import unicodedata
from statistics import median

import pymupdf

from app import v2_ocr as O

# Field -> header label. Matched against a whole header cell (words joined with no spaces, lower case).
LABELS = (
    ('tax', re.compile(r'เลข\S*ผู้เสียภาษี|เลขประจำตัว|taxid|taxno|^tax')),
    ('acct', re.compile(r'รหัสบัญชี|accountcode|^account')),
    ('code', re.compile(r'^รหัส|^code|^vendorcode|^customercode')),
    ('name', re.compile(r'^ชื่อ|^name')),
    ('addr', re.compile(r'^ที่อยู่|^address')),
    ('tel', re.compile(r'^โทร|^tel|^phone')),
)
FOOTER = re.compile(r'next\s*page|end\s*of\s*report|\*\*\*|^รวม|^total|เงื่อนไขการพิมพ์|^พิมพ์โดย', re.I)
EMPTY = {'', '.', '-', '0', '..', '--'}
COMPANY = re.compile(r'^(บริษัท|บจก|บมจ|ห้างหุ้นส่วน|ห้างหุ่นส่วน|หจก|หสน|ธนาคาร|มูลนิธิ|สมาคม|สหกรณ์|สำนักงาน|การไฟฟ้า|การประปา|กรม|กระทรวง|องค์การ|มหาวิทยาลัย|โรงพยาบาล|โรงเรียน|สถานี)|(co\.?,?\s*ltd|limited|company|corp|inc\.?)\b', re.I)
PERSON = re.compile(r'^(นาย|นางสาว|นาง|คุณ|น\.ส\.|ด\.ช\.|ด\.ญ\.|mr\.?|mrs\.?|ms\.?|miss)(?=\s|[ก-๙])', re.I)


def _norm(w):
    return unicodedata.normalize('NFC', w).replace(*O.SARA_AM)


def _words(page):
    thai = bool(O._THAI.search(page.get_text()))
    seen, out = set(), []
    for x0, y0, x1, y1, w, *_ in page.get_text('words'):
        w = _norm(O.repair_legacy_thai(w, thai)).strip()
        key = (w, round(x0), round(y0))
        if not w or key in seen:  # some report printers draw every word twice (fake bold)
            continue
        seen.add(key); out.append((x0, y0, x1, y1, w))
    return out


def _lines(words):
    if not words:
        return []
    h = median(w[3] - w[1] for w in words)
    lines = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        yc = (w[1] + w[3]) / 2
        if lines and abs(yc - lines[-1][0]) < 0.45 * h:
            lines[-1][1].append(w)
        else:
            lines.append([yc, [w]])
    return [sorted(ws) for _, ws in lines]


def _field(label):
    key = re.sub(r'[\s:.]', '', label).lower()
    return next((f for f, rx in LABELS if rx.search(key)), None)


def _header(lines, width):
    for i, ws in enumerate(lines):
        cells = [(s[0][0], s[-1][2], _field(''.join(w[4] for w in s))) for s in O._split_gaps(ws, width)]
        fields = [c[2] for c in cells]
        if 'code' in fields and 'name' in fields and len(set(f for f in fields if f)) == len([f for f in fields if f]):
            return i, cells
    return None, None


def _column_starts(cells, data, width):
    """Left edge of each column. Headers may be left-aligned with their values or centred over them, so the start
    is the most common left edge of data cells between the previous header and this one. Only words that open a
    cell (after a column gap) count: the second word of an address must not look like a column."""
    lefts = [seg[0][0] for ws in data for seg in O._split_gaps(ws, width)]
    need = max(2, 0.3 * len(data))

    def frequent(lo, hi):
        """(left edge, count) of the aligned left edges in (lo, hi], most common first."""
        xs = sorted(x for x in lefts if lo < x <= hi)
        groups = []
        for x in xs:
            if groups and x - groups[-1][0] <= 2:  # anchored on the first edge: no chaining across a line
                groups[-1].append(x)
            else:
                groups.append([x])
        return sorted(((g[0], len(g)) for g in groups if len(g) >= need), key=lambda g: -g[1])

    starts, prev = [], -1.0
    for x0, x1, f in cells:
        cands = frequent(prev, x0 + 2)
        at_header = [x for x, _ in cands if abs(x - x0) <= 3]  # left-aligned header
        start = at_header[0] if at_header else cands[0][0] if cands else x0 - 3
        starts.append((start, f)); prev = x1
    # Columns printed after the last header without a label of their own (e.g. a balance "0" next to the phone).
    for x, _ in frequent(cells[-1][1] + 0.02 * width, float('inf')):
        starts.append((x, None))
    starts.sort()
    return starts


def parse_page(page):
    """[{field: text}] for a register page, or None when the page is not a text-layer register report."""
    if not O.text_layer_quality(page):
        return None
    lines = _lines(_words(page))
    hi, cells = _header(lines, page.rect.width)
    if hi is None:
        return None
    data = []
    for ws in lines[hi + 1:]:
        if FOOTER.search(' '.join(w[4] for w in ws).strip()):
            break
        data.append(ws)
    if not data:
        return []
    starts = _column_starts(cells, data, page.rect.width)
    code_x = next(x for x, f in starts if f == 'code')

    def col(x):
        k = max((i for i, (s, _) in enumerate(starts) if x >= s - 0.5), default=0)
        return starts[k][1]
    rows = []
    for ws in data:
        vals = {}
        for w in ws:
            f = col(w[0])
            if f:
                vals.setdefault(f, []).append(w[4])
        has_code = any(col(w[0]) == 'code' and w[0] >= code_x - 0.5 for w in ws) and 'code' in vals
        if has_code:
            rows.append({f: ' '.join(v) for f, v in vals.items()})
        elif rows:  # a wrapped name or address line continues the row above
            for f, v in vals.items():
                rows[-1][f] = (rows[-1].get(f, '') + ' ' + ' '.join(v)).strip()
    return [_clean(r) for r in rows]


def _clean(r):
    out = {}
    for f in ('code', 'name', 'addr', 'tel', 'acct', 'tax'):
        v = re.sub(r'\s+', ' ', r.get(f) or '').strip()
        out[f] = None if v in EMPTY else v
    if out['code']:
        out['code'] = out['code'].replace(' ', '')
    if out['tel'] and not re.search(r'\d{3}', out['tel']):
        out['tel'] = None
    if out['tax']:
        d = re.sub(r'[\s-]', '', out['tax'])
        out['tax'] = d if re.fullmatch(r'\d{13}', d) else None
    return out


def person_type(name):
    if not name:
        return None
    if PERSON.search(name):
        return '0'
    if COMPANY.search(name):
        return '1'
    return None


def read_pdf(raw):
    """{page_no: rows} for the register pages of a PDF (page numbers from 1)."""
    if not raw.startswith(b'%PDF-'):
        return {}
    out = {}
    with pymupdf.open(stream=raw, filetype='pdf') as doc:
        for n, p in enumerate(doc, 1):
            rows = parse_page(p)
            if rows is not None:
                out[n] = rows
    return out


# ---- mapping onto the caller's schema -------------------------------------------------------------------------
KEYS = (('code', r'code'), ('name', r'name_?1|name|name_?th'), ('tax', r'tax_?no|tax_?id'), ('addr', r'address'),
        ('tel', r'telephone|tel|phone'), ('acct', r'account_?code'), ('ptype', r'person_?type'))


def record_list_path(schema):
    """(path to the records array, item keys) when the schema asks for a list of party records."""
    def walk(node, path):
        if not isinstance(node, dict):
            return None
        if node.get('type') == 'array' and isinstance(node.get('items'), dict):
            props = node['items'].get('properties') or {}
            keys = {n: next((k for k in props if re.fullmatch(rx, k, re.I)), None) for n, rx in KEYS}
            if keys['code'] and keys['name']:
                return path, list(props), keys
        for k, v in (node.get('properties') or {}).items():
            r = walk(v, path + (k,))
            if r:
                return r
        return None
    return walk(schema, ())


SPACED_AM = re.compile(r'(?<=[\u0e01-\u0e2e\u0e48-\u0e4c])[ \t]+(?=\u0e33)')


def clean_thai(s):
    """Thai marks split by the PDF font: 'จ ำกัด' -> 'จำกัด', 'เเ' -> 'แ', 'นํ้า' -> 'น้ำ'."""
    if not isinstance(s, str):
        return s
    s = SPACED_AM.sub('', s)
    s = re.sub('\u0e4d([\u0e48-\u0e4b])\u0e32', '\\1\u0e33', s)  # nikhahit + tone + aa
    s = s.replace('\u0e4d\u0e32', '\u0e33').replace('\u0e40\u0e40', '\u0e41')
    s = re.sub(r'(?<![\u0e01-\u0e4f])บริษ[\u0e4d\u0e34\u0e31]?ท(?![\u0e30-\u0e4f])', 'บริษัท', s)  # บริษํท / บริษท misread
    return s


def ptype_mapping(task):
    """The task's own PersonType codes, e.g. '"0" = บุคคลธรรมดา หรือ "1" = นิติบุคคล'; None when not defined."""
    p = re.search(r'["\']?(\d)["\']?\s*=\s*บุคคลธรรมดา', task or '')
    c = re.search(r'["\']?(\d)["\']?\s*=\s*นิติบุคคล', task or '')
    return (p.group(1), c.group(1)) if p and c else None


def apply(rec, rows, schema, task):
    """Replace the records list in rec with the register rows. Returns change notes."""
    found = record_list_path(schema)
    if not found or not isinstance(rec, dict) or not rows:
        return []
    path, order, keys = found
    node = rec
    for k in path[:-1]:
        if not isinstance(node.get(k), dict):
            node[k] = {}
        node = node[k]
    old = node.get(path[-1]) if isinstance(node.get(path[-1]), list) else []
    mapping = ptype_mapping(task)
    new = []
    for r in rows:
        item = {k: None for k in order}
        for f in ('code', 'name', 'tax', 'addr', 'tel', 'acct'):
            if keys[f]:
                item[keys[f]] = clean_thai(r[f]) if f in ('name', 'addr') else r[f]
        if keys['ptype'] and mapping:
            t = person_type(clean_thai(r['name']))
            item[keys['ptype']] = None if t is None else mapping[0] if t == '0' else mapping[1]
        new.append(item)
    node[path[-1]] = new
    return [{'field': '.'.join(path), 'from': f'{len(old)} records (VLM)', 'to': f'{len(new)} records (text layer)',
             'reason': 'register_rows_from_text_layer', 'source': 'pdf_text'}]
