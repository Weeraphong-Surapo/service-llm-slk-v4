"""Validation engine for the OCR-first pipeline: evidence for every mapped value, plus document checks.

Every leaf of the mapped record is looked up in the page's OCR blocks. Values are never changed
here; this module only reports evidence and issues. The exception handler decides what to re-read
and `decide_*` functions accept a candidate only when a rule proves it (checksum, equation, or a
character-class pattern). Field-name hints below are used only to pick which checks apply.
"""
import difflib
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from .v2_postcheck import valid_tax_id

NUM = re.compile(r'(?<![\d,.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\d,.])-?\d+(?:\.\d+)?')
DATE = re.compile(r'(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})')
# Characters OCR and VLMs confuse. Within an alphabetic prefix the letter reading is the valid one;
# inside a run of digits the digit reading is.
LETTER_OF = {'1': 'IJTL', '0': 'ODQ', '5': 'S', '8': 'B', '2': 'Z', '6': 'G', '7': 'T', '4': 'A'}
DIGIT_OF = {'I': '1', 'l': '1', 'J': '1', 'T': '7', 'O': '0', 'o': '0', 'D': '0', 'Q': '0', 'S': '5', 's': '5',
            'B': '8', 'Z': '2', 'G': '6', 'A': '4'}
CONFUSABLE = set(LETTER_OF) | set(DIGIT_OF) | {'ต', 'ค', 'ฅ', 'ด', 'ศ'}
# Names that identify summary amounts and statement columns (checks only; outputs keep the caller's keys).
TOTAL_KEYS = ('total_amount', 'subtotal', 'subtotal_net', 'total_before_vat', 'sum_of_item_amount')
VAT_KEYS = ('vat_amount', 'vat', 'tax_amount')
GRAND_KEYS = ('grand_total', 'net_amount', 'total_including_vat')
TAXID_KEY = re.compile(r'(^|_)tax_?id$|^taxid$|เลขประจำตัวผู้เสียภาษี', re.I)
DOCNO_KEY = re.compile(r'^(document_?(number|no)|doc_?(no|number)|invoice_?(no|number)|receipt_?(no|number)|bill_?no|เลขที่(เอกสาร|ใบกำกับ)?)$', re.I)
SELLER_KEY = re.compile(r'seller|vendor|supplier|issuer|ผู้ขาย', re.I)
BUYER_KEY = re.compile(r'buyer|customer|client|sold_?to|ผู้ซื้อ|ลูกค้า', re.I)
BALANCE = re.compile(r'balance|คงเหลือ', re.I)
DEBIT = re.compile(r'withdraw|debit|ถอน|ลูกหนี้|^out$|paid_out', re.I)
CREDIT = re.compile(r'deposit|credit|ฝาก|เจ้าหนี้|^in$|paid_in', re.I)


def fold(s):
    return ''.join(unicodedata.normalize('NFKC', str(s)).casefold().split())


def compact_id(s):
    return re.sub(r'[\s\-_/.:]', '', unicodedata.normalize('NFKC', str(s))).upper()


def numbers_in(text):
    out = []
    for m in NUM.finditer(text.replace(' ', '') if re.fullmatch(r'[\d ,.]+', text.strip() or 'x') else text):
        try:
            out.append(Decimal(m.group().replace(',', '')))
        except InvalidOperation:
            pass
    return out


def is_id_like(v):
    """A code-like string: letters and digits mixed, short, no inner spaces (a document number, a tax id)."""
    if not isinstance(v, str):
        return False
    s = v.strip()
    return 4 <= len(s) <= 32 and ' ' not in s and bool(re.search(r'\d', s)) and not DATE.fullmatch(s)


def is_amount(v):
    """A money-like number: has decimals or at least three digits (not a row number or a small count)."""
    return type(v) in (int, float) and (abs(v) >= 100 or (isinstance(v, float) and v != int(v)))


def leaves(rec, path=()):
    """Yield (path tuple, value) for every scalar leaf."""
    if isinstance(rec, dict):
        for k, v in rec.items():
            yield from leaves(v, path + (k,))
    elif isinstance(rec, list):
        for i, v in enumerate(rec):
            yield from leaves(v, path + (i,))
    else:
        yield path, rec


def path_str(path):
    return ''.join(f'[{p}]' if isinstance(p, int) else ('.' if i else '') + p for i, p in enumerate(path))


def get(rec, path):
    for p in path:
        rec = rec[p]
    return rec


def put(rec, path, value):
    for p in path[:-1]:
        rec = rec[p]
    rec[path[-1]] = value


def _date_match(value, text):
    m = DATE.search(value)
    if not m:
        return False
    d, mo, y = int(m[1]), int(m[2]), int(m[3])
    for n in DATE.finditer(text):
        if int(n[1]) == d and int(n[2]) == mo:
            yy = int(n[3])
            if yy == y or abs(yy - y) == 543 or yy % 100 == y % 100:
                return True
    return False


def locate(value, page, rows=None):
    """Evidence for one value: status exact|near|unsupported, block ids and their lowest confidence."""
    blocks = page.blocks
    if isinstance(value, bool) or value is None or value == '':
        return {'status': 'none', 'blocks': [], 'confidence': None}
    hits, near = [], []
    if type(value) in (int, float):
        want = Decimal(str(value))
        for b in blocks:
            for n in numbers_in(b.text):
                if abs(n - want) < Decimal('0.005'):
                    clean = re.fullmatch(r'[\s\d,.%()\-฿]*(?:บาท|thb|baht)?', b.text.strip(), re.I) is not None or len(b.text) > 12
                    (hits if clean else near).append(b)
                    break
    else:
        s = str(value)
        cv = compact_id(s)
        if DATE.search(s) and len(s) <= 24:
            hits = [b for b in blocks if _date_match(s, b.text)]
        elif is_id_like(s) or (re.sub(r'\D', '', s) and len(re.sub(r'\D', '', s)) >= 6):
            for b in blocks:
                cb = compact_id(b.text)
                if cv and cv in cb:
                    hits.append(b)
                elif re.sub(r'\D', '', cv) and len(re.sub(r'\D', '', cv)) >= 6 and re.sub(r'\D', '', cv) in re.sub(r'\D', '', cb):
                    near.append(b)
            if not hits and rows:
                for r in rows:  # a value split across two blocks of one line
                    if cv and cv in compact_id(''.join(b.text for b in r.blocks)):
                        hits.extend(r.blocks); break
        else:
            fv = fold(s)
            for b in blocks:
                fb = fold(b.text)
                if fv and (fv in fb or (len(fb) >= 3 and fb in fv and len(fb) >= 0.5 * len(fv))):
                    hits.append(b)
            if not hits and len(fv) >= 4:
                best = max(blocks, key=lambda b: difflib.SequenceMatcher(None, fv, fold(b.text)).ratio(), default=None)
                if best is not None and difflib.SequenceMatcher(None, fv, fold(best.text)).ratio() >= 0.75:
                    near.append(best)
    found = hits or near
    confs = [b.confidence for b in found if b.confidence is not None]
    return {'status': 'exact' if hits else 'near' if near else 'unsupported',
            'blocks': [b.id for b in found[:4]], 'confidence': min(confs) if confs else None}


def evidence(rec, page, rows=None):
    return {path: locate(v, page, rows) for path, v in leaves(rec) if v is not None and not isinstance(v, bool)}


# ---- document rules -----------------------------------------------------------------
def _num(v):
    return type(v) in (int, float)


def _close(a, b, tol=0.011):
    return _num(a) and _num(b) and abs(a - b) <= tol


def summary_equation(rec):
    """(paths, ok) for total + vat = grand when the record uses standard summary names; else None."""
    for holder_path in (('summary',), ()):
        try:
            h = get(rec, holder_path)
        except (KeyError, TypeError):
            continue
        if not isinstance(h, dict):
            continue
        keys = {name: next((k for k in h if k.lower() in names), None)
                for name, names in (('total', TOTAL_KEYS), ('vat', VAT_KEYS), ('grand', GRAND_KEYS))}
        if all(keys.values()) and all(_num(h[k]) for k in keys.values()):
            t, v, g = (h[keys[n]] for n in ('total', 'vat', 'grand'))
            disc = next((h[k] for k in h if k.lower() in ('discount', 'discount_amount') and _num(h[k])), 0)
            ok = _close(t + v, g) or _close(t - disc + v, g)
            return [holder_path + (keys[n],) for n in ('total', 'vat', 'grand')], ok
    return None


def item_rows(rec):
    """Yield (path, row) for list-of-dict rows anywhere one level below the record."""
    if isinstance(rec, dict):
        for k, v in rec.items():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                for i, row in enumerate(v):
                    yield (k, i), row


def item_equation(row):
    """(qty_key, price_key, amount_key, ok) when a row has quantity, unit price and amount numbers."""
    q = next((k for k in row if re.fullmatch(r'(qty|quantity|จำนวน)', k, re.I)), None)
    u = next((k for k in row if re.fullmatch(r'(unit_?price|price|ราคาต่อหน่วย)', k, re.I)), None)
    a = next((k for k in row if re.fullmatch(r'(amount|line_?total|จำนวนเงิน)', k, re.I)), None)
    if q and u and a and all(_num(row[k]) for k in (q, u, a)):
        return q, u, a, abs(row[q] * row[u] - row[a]) <= max(0.011, abs(row[a]) * 0.0015)
    return None


def balance_breaks(rec):
    """Rows of a statement table whose balance does not follow from the previous row.

    Returns [(list_key, index, (debit_key, credit_key, balance_key))]; empty when the table has no
    balance column or fewer than two balances.
    """
    out = []
    for key, rows in ((k, v) for k, v in (rec.items() if isinstance(rec, dict) else []) if isinstance(v, list)):
        if not rows or not all(isinstance(r, dict) for r in rows):
            continue
        bal = next((k for k in rows[0] if BALANCE.search(k)), None)
        deb = next((k for k in rows[0] if DEBIT.search(k)), None)
        cre = next((k for k in rows[0] if CREDIT.search(k)), None)
        amt = next((k for k in rows[0] if re.fullmatch(r'amount|จำนวนเงิน', k, re.I)), None)
        if not bal or not (deb or cre or amt):
            continue
        prev = None
        for i, r in enumerate(rows):
            b = r.get(bal)
            if not _num(b):
                prev = None; continue
            if prev is not None:
                d = r.get(deb) if deb else None; c = r.get(cre) if cre else None
                d = d if _num(d) else 0; c = c if _num(c) else 0
                if amt and not deb and not cre and _num(r.get(amt)):
                    ok = _close(prev - abs(r[amt]), b) or _close(prev + abs(r[amt]), b)
                else:
                    ok = _close(prev - d + c, b)
                if not ok:
                    out.append((key, i, (deb, cre, bal, amt)))
            prev = b
    return out


# ---- decisions on VLM candidates ------------------------------------------------------
def pattern_fix(ocr_value, candidate):
    """Accept `candidate` over `ocr_value` when they differ only by confusable characters and the
    candidate is the valid character class at every differing position (letters in the alphabetic
    prefix, digits inside digit runs), or when the candidate only restores a clipped leading letter."""
    a, b = str(ocr_value), str(candidate)
    if a == b:
        return None
    if len(b) == len(a) + 1 and b[1:] == a and b[0].isalpha():
        return 'leading_character_restored'
    if len(a) != len(b):
        return None
    # The alphabetic prefix ends where both readings agree on a run of three digits.
    prefix_end = next((i for i in range(len(b) - 2) if a[i:i + 3] == b[i:i + 3] and b[i:i + 3].isdigit()), len(b))
    for i, (x, y) in enumerate(zip(a, b)):
        if x == y:
            continue
        if x not in CONFUSABLE and y not in CONFUSABLE:
            return None
        if i < prefix_end:
            if not (y.isalpha() and y in LETTER_OF.get(x, '')):  # prefix: a letter replaces its look-alike digit
                return None
        else:
            if not (y.isdigit() and DIGIT_OF.get(x) == y):  # digit run: a digit replaces its look-alike letter
                return None
    return 'validated_by_document_pattern'


def decide_tax_id(current, candidates, other_id=''):
    for c in candidates:
        d = re.sub(r'\D', '', str(c))
        if valid_tax_id(d) and d != other_id and d != re.sub(r'\D', '', str(current or '')):
            return d
    return None


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def digits_close(a, b, limit=2):
    """Two readings of the same printed number: digit strings within `limit` edits (same magnitude)."""
    da, db = re.sub(r'\D', '', str(a)), re.sub(r'\D', '', str(b))
    if not da or not db or abs(len(da) - len(db)) > 1:
        return False
    return edit_distance(da, db) <= limit


def header_paths(rec, path=()):
    """(path, value) for scalar leaves outside arrays."""
    for p, v in leaves(rec):
        if not any(isinstance(x, int) for x in p):
            yield p, v


def tax_id_digits(v):
    """13 digits when the string is a Thai tax id with a valid check digit (spaces/dashes allowed)."""
    if isinstance(v, str) and re.fullmatch(r'[\d\s-]+', v.strip()):
        d = re.sub(r'\D', '', v)
        if valid_tax_id(d):
            return d
    return None


def conflicts(rec):
    """Values the mapper placed in the wrong field: a tax id in a non-tax-id field, one tax id in two
    party fields, or the same code in two different header fields. Returns [(top_level_key, reason, value)]."""
    out = []
    heads = list(header_paths(rec))
    tax = [(p, tax_id_digits(v)) for p, v in heads if TAXID_KEY.search(str(p[-1])) and tax_id_digits(v)]
    for p, v in heads:
        if isinstance(v, str) and not TAXID_KEY.search(str(p[-1])) and tax_id_digits(v) and DOCNO_KEY.search(str(p[-1])):
            out.append((p[0], 'tax_id_in_document_number', v))
    for i, (p, d) in enumerate(tax):
        for q, e in tax[i + 1:]:
            if d == e and p[0] != q[0]:
                out.extend([(p[0], 'same_tax_id_for_two_parties', d), (q[0], 'same_tax_id_for_two_parties', d)])
    codes = [(p, compact_id(v)) for p, v in heads if is_id_like(v) and re.search(r'[A-Za-z]', v)]
    for i, (p, c) in enumerate(codes):
        for q, d in codes[i + 1:]:
            if c == d and p[0] != q[0] and (DOCNO_KEY.search(str(p[-1])) or DOCNO_KEY.search(str(q[-1]))):
                k = p if DOCNO_KEY.search(str(p[-1])) else q
                out.append((k[0], 'document_number_repeats_another_field', c))
    return out


def missing_keys(rec):
    """Header document numbers and tax ids the mapper left empty: (path, kind, side)."""
    out = []
    for p, v in header_paths(rec):
        if v not in (None, ''):
            continue
        key = str(p[-1]); side = ' '.join(str(x) for x in p[:-1])
        if TAXID_KEY.search(key):
            out.append((p, 'tax_id', 'seller' if SELLER_KEY.search(side) else 'buyer' if BUYER_KEY.search(side) else None))
        elif DOCNO_KEY.search(key):
            out.append((p, 'document_number', None))
    return out


DOC_LABEL = re.compile(r'เลขที่|no\.?$|no\b|number|invoice|ใบกำกับ|ใบเสร็จ|receipt|เอกสาร', re.I)
NOT_DOC_LABEL = re.compile(r'ใบสั่ง|p/?o\b|order|ที่อยู่|address|โทร|tel|fax|บัญชี|account|ref|อ้างอิง|ทะเบียน|หมู่|ถนน|ซอย', re.I)
BUYER_LABEL = re.compile(r'ลูกค้า|ผู้ซื้อ|customer|sold\s*to|bill\s*to|buyer|นามผู้', re.I)


def _row_of(rows, block_id):
    return next((i for i, r in enumerate(rows) if any(b.id == block_id for b in r.blocks)), None)


def label_context(rows, block_id, before=2):
    """Text left of the block on its row plus the rows just above it."""
    i = _row_of(rows, block_id)
    if i is None:
        return ''
    row = rows[i]
    me = next(b for b in row.blocks if b.id == block_id)
    # A label is near: on the same line within a quarter page to the left, or above with overlapping x.
    width = max(b.bbox[2] for r in rows for b in r.blocks) or 1
    left = ' '.join(b.text for b in row.blocks if b.bbox[2] <= me.bbox[0] + 2 and me.bbox[0] - b.bbox[2] < 0.25 * width)
    above = ' '.join(b.text for r in rows[max(0, i - before):i] for b in r.blocks
                     if min(b.bbox[2], me.bbox[2]) - max(b.bbox[0], me.bbox[0]) > -0.1 * (me.bbox[2] - me.bbox[0] + 1))
    return (left + ' ' + above).strip()


def suspicious_document_number(rec, ev, rows):
    """Top-level keys whose document number sits next to a P/O, address or account label, not a number label."""
    out = []
    for p, v in header_paths(rec):
        if not DOCNO_KEY.search(str(p[-1])) or not isinstance(v, str) or not ev.get(p, {}).get('blocks'):
            continue
        b = ev[p]['blocks'][0]
        i = _row_of(rows, b)
        row = rows[i] if i is not None else None
        me = next((x for x in row.blocks if x.id == b), None) if row else None
        own = me.text if me else ''
        ctx = label_context(rows, b)
        if NOT_DOC_LABEL.search(own.replace(v, '')) or (NOT_DOC_LABEL.search(ctx) and not DOC_LABEL.search(own.replace(v, '') or ctx[-30:])):
            out.append((p[0], 'document_number_label_mismatch', v))
    return out


def swapped_parties(rec, ev, rows):
    """Seller and buyer tax ids look swapped: the seller id is printed under a buyer label and the buyer id is not."""
    paths = {}
    for p, v in header_paths(rec):
        if TAXID_KEY.search(str(p[-1])) and tax_id_digits(v) and ev.get(p, {}).get('blocks'):
            side = ' '.join(str(x) for x in p[:-1]) + ' ' + str(p[-1])
            if SELLER_KEY.search(side):
                paths['seller'] = p
            elif BUYER_KEY.search(side):
                paths['buyer'] = p
    if len(paths) < 2:
        return []
    def under_buyer(p):
        return bool(BUYER_LABEL.search(label_context(rows, ev[p]['blocks'][0], before=4)))
    if under_buyer(paths['seller']) and not under_buyer(paths['buyer']):
        return [(paths['seller'][0], 'parties_swapped', None), (paths['buyer'][0], 'parties_swapped', None)]
    return []


def statement_schema(schema):
    """True when the caller asks for a table with a balance column next to money-in/out or amount columns."""
    for prop in (schema or {}).get('properties', {}).values():
        items = prop.get('items') if prop.get('type') == 'array' else None
        keys = list((items or {}).get('properties', {}))
        if any(BALANCE.search(k) for k in keys) and any(DEBIT.search(k) or CREDIT.search(k) or re.fullmatch(r'amount|จำนวนเงิน', k, re.I) for k in keys):
            return True
    return False
