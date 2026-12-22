"""OCR cross-check of a VLM page result (V2_OCR_VERIFY=1 on the vlm pipeline).

The VLM reads the page image and writes the JSON; PaddleOCR reads the same page independently
(~0.3 s on GPU). A VLM value is replaced only when the OCR text proves another value:

* tax ids: a 13-digit id that passes its check digit, printed on the page, on the matching side
  (buyer label above/left of it, or not), and not the other party's id;
* document numbers: an OCR token that differs from the VLM value only by look-alike characters
  in a valid position, or the token printed beside a document-number label when the VLM value sits
  beside a P/O, address or account label;
* amounts: an OCR number that differs by one misread digit, dropped decimals or a factor of 1000,
  accepted only when it makes a failing equation hold (total + VAT = grand total, qty x price =
  amount, item amounts add up to the total); item amounts with no trace on the page are removed
  when the remaining rows already add up to the printed total.

Everything else stays as the VLM read it. Each change is recorded with source 'ocr+rule'.
"""
import os
import re
from decimal import Decimal

from . import v2_validate as V
from .v2_exceptions import note
from .v2_layout import group_rows

ID_RUN = re.compile(r'\d[\d\s-]{11,22}\d')
TAX_LABEL = re.compile(r'ภาษ|ภาช|ภาซ|ประจ|tax\s*id|tax\s*no|ผู้เสีย|ผูเสีย|ผู่เส', re.I)


RUN12 = re.compile(r'\d[\d\s-]{10,22}\d')


def digit_runs(page):
    """[(digits, block)] for every 12-14 digit run on the page, valid or not (to locate misread ids)."""
    return [(re.sub(r'\D', '', m.group()), b) for b in page.blocks for m in RUN12.finditer(b.text)
            if 12 <= len(re.sub(r'\D', '', m.group())) <= 14]


def ocr_tax_ids(page, rows):
    """[(13 digits, block, side)] for every check-digit-valid tax id printed on the page.

    A 12-digit run beside a tax-id label whose zero-prefixed form passes the check digit is the same id with
    its leading 0 lost (often eaten by a bracket, "(105550090936")."""
    out, seen = [], set()
    for b in page.blocks:
        for m in RUN12.finditer(b.text):
            d = re.sub(r'\D', '', m.group())
            padded = False
            if len(d) == 12 and TAX_LABEL.search(b.text[:m.start()] + ' ' + V.label_context(rows, b.id, before=1)) \
                    and V.valid_tax_id('0' + d):
                d, padded = '0' + d, True
            if len(d) == 13 and V.valid_tax_id(d) and d not in seen:
                seen.add(d)
                ctx = b.text[:m.start()] + ' ' + V.label_context(rows, b.id, before=4)
                # A repaired id is weaker evidence: it may only fill a party whose counterpart is already known.
                out.append((d, b, 'repaired' if padded else 'buyer' if V.BUYER_LABEL.search(ctx) else 'other'))
        for d in _glyph_ids(b, rows):
            if d not in seen:
                seen.add(d)
                out.append((d, b, 'repaired'))
    return out


GLYPH_ID = re.compile(r'\d[\dรSsOolI\s-]{11,20}[\dรSsOolI]')
GLYPH_DIGIT = str.maketrans({'ร': '5', 'S': '5', 's': '5', 'O': '0', 'o': '0', 'l': '1', 'I': '1'})


def _glyph_ids(b, rows):
    """A tax id printed beside a tax-id label whose digits OCR read as look-alike glyphs (0105ร56020301, ร for 5):
    the glyphs mapped back to digits, accepted only when the check digit then passes."""
    out = []
    for m in GLYPH_ID.finditer(b.text):
        parts = re.split(r'[\s-]+', m.group())
        while parts and not re.search(r'\d', parts[-1]):
            parts.pop()  # a word after the id (…5271 Original), not part of it
        raw = ''.join(parts)
        if len(re.findall(r'\d', raw)) < 8 or len(re.findall(r'[รSsOolI]', raw)) > 3:
            continue
        d = re.sub(r'\D', '', raw.translate(GLYPH_DIGIT))
        if len(d) == 13 and V.valid_tax_id(d) and TAX_LABEL.search(b.text[:m.start()] + ' ' + V.label_context(rows, b.id, before=1)):
            out.append(d)
    return out


def _party_paths(rec):
    found = {}
    for p, v in V.header_paths(rec):
        if not V.TAXID_KEY.search(str(p[-1])):
            continue
        where = ' '.join(str(x) for x in p)
        side = 'seller' if V.SELLER_KEY.search(where) else 'buyer' if V.BUYER_KEY.search(where) else None
        if side and side not in found:
            found[side] = p
    return found


def fix_tax_ids(rec, page, rows, changes):
    ids = ocr_tax_ids(page, rows)
    if not ids:
        return
    paths = _party_paths(rec)
    if not paths:
        return
    side_of = {d: s for d, _, s in ids}
    cur = {k: V.tax_id_digits(V.get(rec, p)) for k, p in paths.items()}
    # Swapped: the seller's value is printed under the buyer label and the buyer's is not.
    if len(paths) == 2 and cur.get('seller') and cur.get('buyer') and cur['seller'] != cur['buyer'] \
            and side_of.get(cur['seller']) == 'buyer' and side_of.get(cur['buyer']) == 'other':
        s, b = V.get(rec, paths['seller']), V.get(rec, paths['buyer'])
        V.put(rec, paths['seller'], b); V.put(rec, paths['buyer'], s)
        changes.append(note(V.path_str(paths['seller']), s, b, 'tax_ids_swapped_by_ocr_labels', 'ocr+rule'))
        changes.append(note(V.path_str(paths['buyer']), b, s, 'tax_ids_swapped_by_ocr_labels', 'ocr+rule'))
        return
    # The buyer's id in the seller field while the buyer field is empty: OCR shows it under the buyer label.
    issuer_ids = [d for d, _, k in ids if k == 'other' and d != cur.get('seller')]
    # An id OCR reads only through a repair (a glyph for a digit) counts too when the issuer's own id is printed clean elsewhere.
    if len(paths) == 2 and cur.get('seller') and not cur.get('buyer') and \
            (side_of.get(cur['seller']) == 'buyer' or (side_of.get(cur['seller']) == 'repaired' and len(issuer_ids) == 1)):
        s = V.get(rec, paths['seller'])
        V.put(rec, paths['buyer'], cur['seller']); V.put(rec, paths['seller'], None)
        changes.append(note(V.path_str(paths['buyer']), None, cur['seller'], 'tax_id_moved_to_buyer_by_ocr_label', 'ocr+rule'))
        changes.append(note(V.path_str(paths['seller']), s, None, 'tax_id_moved_to_buyer_by_ocr_label', 'ocr+rule'))
        cur['buyer'], cur['seller'] = cur['seller'], None
    want = {'seller': 'other', 'buyer': 'buyer'}
    # Two passes: the buyer's fallback needs the seller's id, which the seller's turn may fill after the buyer's.
    for side, p in [*paths.items(), *paths.items()]:
        other = next((cur[k] for k in cur if k != side), None)
        mine = cur.get(side)
        if mine and mine in side_of and mine != other:
            continue  # printed on the page and not the other party's: keep
        if mine and mine != other and any(len(d) == 13 and V.digits_close(d, mine, 2) for d, _ in digit_runs(page)):
            continue  # a valid VLM reading of an id OCR misread by a digit or two: keep
        if mine and mine == other and side_of.get(mine) == want[side]:
            continue  # the shared id really is this side's; the other side is fixed in its own turn
        pool = [d for d, _, s in ids if d != other and s == want[side]]
        if not pool and not mine and other:
            # Receipts often print the customer's id without a customer label: when exactly one other valid id is
            # printed and the other party's id (read by the VLM, possibly misread by OCR) is found on the page,
            # the remaining id is this party's, provided the issuer's id is printed above the customer's.
            y = {d: b.bbox[1] for d, b, _ in ids}
            other_y = y.get(other)
            if other_y is None:
                near = [b.bbox[1] for d, b in digit_runs(page) if len(d) == 13 and V.digits_close(d, other, 2)]
                other_y = near[0] if len(near) == 1 else None
            # A zero-padded 12-digit run is a weak reading (a faded id passes the check digit by chance): left to the crop re-read.
            # (a bracket right before the run is the usual eater of a leading 0: that one stays).
            twelve = {r for r, b in digit_runs(page) if len(r) == 12 and '(' + r[:3] not in re.sub(r'\s', '', b.text)}
            rest = [d for d in y if d != other and not V.digits_close(d, other, 2) and d[1:] not in twelve]
            if other_y is not None and len(rest) == 1 and \
                    ((side == 'buyer' and y[rest[0]] > other_y) or (side == 'seller' and y[rest[0]] < other_y)):
                pool = rest
        if len(pool) == 1 and pool[0] != mine:
            old = V.get(rec, p)
            V.put(rec, p, pool[0]); cur[side] = pool[0]
            changes.append(note(V.path_str(p), old, pool[0], 'tax_id_from_ocr_checksum_side', 'ocr+rule'))


BUYER_BOX = re.compile(r'ลูกค้า|ผู้ซื้อ|customer|sold\s*to|bill\s*to|buyer|นามผู้|ได้รับเงินจาก|received\s*from', re.I)
AR_KEY = re.compile(r'(^|_)ar_?(code|id)$|customer_?(code|id)$|รหัสลูกหนี้', re.I)


def fix_sides_by_buyer_box(rec, page, rows, changes):
    """Two tax ids printed on opposite halves of the page and every customer label ("ได้รับเงินจาก",
    "นามผู้ซื้อ", "Customer", ...) on one half: the id on that half is the buyer's. Fixes a VLM that gave the
    seller's id as the buyer's (and the reverse). An AR/customer code that mirrored the wrong buyer id follows."""
    paths = _party_paths(rec)
    if 'buyer' not in paths:
        return
    ids = [(d, b) for d, b, s in ocr_tax_ids(page, rows) if s != 'repaired']
    if len(ids) != 2:
        return
    half = lambda b: (b.bbox[0] + b.bbox[2]) / 2 > page.width / 2
    (d1, b1), (d2, b2) = ids
    if half(b1) == half(b2):
        return
    labels = [b for b in page.blocks if BUYER_BOX.search(b.text) and not RUN12.search(b.text)]
    sides = {half(b) for b in labels}
    if len(sides) != 1:
        return
    s = sides.pop()
    buyer_id, seller_id = (d1, d2) if half(b1) == s else (d2, d1)
    name_p = next((p for p, v in V.header_paths(rec) if isinstance(v, str) and len(v) >= 4 and re.search(r'name|ชื่อ', str(p[-1]), re.I)
                   and V.BUYER_KEY.search(' '.join(str(x) for x in p))), None)
    if name_p:
        ev = V.locate(V.get(rec, name_p), page, rows)
        by_id = {b.id: b for b in page.blocks}
        nb = [by_id[i] for i in ev['blocks'] if i in by_id]
        if len(nb) == 1 and half(nb[0]) != s:
            return  # the buyer's name is printed on the other half: the layout signal is not consistent
    cur_b = V.tax_id_digits(V.get(rec, paths['buyer']))
    if cur_b == buyer_id or (cur_b is not None and cur_b != seller_id):
        return
    old_b = V.get(rec, paths['buyer'])
    V.put(rec, paths['buyer'], buyer_id)
    changes.append(note(V.path_str(paths['buyer']), old_b, buyer_id, 'buyer_tax_id_from_customer_box_side', 'ocr+rule'))
    if 'seller' in paths and V.tax_id_digits(V.get(rec, paths['seller'])) == buyer_id:
        old_s = V.get(rec, paths['seller']); V.put(rec, paths['seller'], seller_id)
        changes.append(note(V.path_str(paths['seller']), old_s, seller_id, 'buyer_tax_id_from_customer_box_side', 'ocr+rule'))
    if old_b is not None:
        for p, v in list(V.header_paths(rec)):
            if AR_KEY.search(str(p[-1])) and isinstance(v, str) and V.tax_id_digits(v) == cur_b:
                V.put(rec, p, buyer_id)
                changes.append(note(V.path_str(p), v, buyer_id, 'customer_code_follows_buyer_tax_id', 'ocr+rule'))


CODE = re.compile(r'[A-Za-z0-9][A-Za-z0-9/.\-]{3,}')


def _tokens(page):
    """Whitespace tokens, plus Latin codes inside tokens glued to a Thai label ("เลขที1V690230" -> "1V690230")."""
    for b in page.blocks:
        for m in re.finditer(r'[^\s:：|]+', b.text):
            yield m.group(), b
            for c in CODE.findall(m.group()):
                if c != m.group():
                    yield c, b


def fix_document_number(rec, page, rows, changes):
    for p, v in list(V.header_paths(rec)):
        if V.DOCNO_KEY.search(str(p[-1])):
            pass
        elif TAXNO_KEY.search(str(p[-1])):
            # A tax-invoice number gets only the look-alike repair (I read as T/1). It is never filled from a label:
            # many tasks leave it empty on purpose (credit sales).
            cur = v if isinstance(v, str) else None
            if cur:
                hits = {_merge_i(cur, t) for t, _ in _tokens(page) if _merge_i(cur, t)}
                if len(hits) == 1:
                    new = hits.pop(); V.put(rec, p, new)
                    changes.append(note(V.path_str(p), cur, new, 'document_number_ocr_lookalike', 'ocr+rule'))
            continue
        else:
            continue
        cur = v if isinstance(v, str) else None
        toks = list(_tokens(page))
        if cur and not PO_VALUE.match(cur):
            if any(V.compact_id(t) == V.compact_id(cur) for t, _ in toks):
                ev = V.locate(cur, page, rows)
                if not ev['blocks'] or not V.suspicious_document_number({p[0]: cur} if len(p) == 1 else rec, {p: ev}, rows):
                    continue
            else:
                hits = {_merge_i(cur, t) for t, _ in toks if _merge_i(cur, t)}
                if len(hits) == 1:
                    new = hits.pop()
                    V.put(rec, p, new)
                    changes.append(note(V.path_str(p), cur, new, 'document_number_ocr_lookalike', 'ocr+rule'))
                    continue
                if any(V.digits_close(t, cur, 1) and len(re.sub(r'\D', '', t)) >= 4 for t, _ in toks):
                    continue  # OCR shows the same number with a different reading: no rule decides, keep the VLM value
        # Missing, not on the page, or a P/O number: take the code printed right after or under a document-number label.
        lab = []
        from .v2_layout import _header_hits
        for ri, r in enumerate(rows):
            if sum(1 for x in r.blocks if _header_hits(x.text)) >= 3:
                continue  # a table header row: its "No." is the item number column
            for i, b in enumerate(r.blocks):
                if re.fullmatch(r'\s*(เลขที่|เลขที|No\.?|Invoice\s*No\.?|เลขที่ใบกำกับ(?:ภาษี)?)\s*[:：#]?\s*', b.text, re.I):
                    below = [x for rr in rows[ri + 1:ri + 3] for x in rr.blocks
                             if min(x.bbox[2], b.bbox[2] + 3 * (b.bbox[2] - b.bbox[0])) - max(x.bbox[0], b.bbox[0] - (b.bbox[2] - b.bbox[0])) > 0]
                    cx = (b.bbox[0] + b.bbox[2]) / 2
                    # The value under this label, not a neighbour's; skip other labels on the way down.
                    below = [x for x in below if V.is_id_like(x.text.strip()) and re.search(r'\d{3}', x.text)]
                    below.sort(key=lambda x: (x.bbox[1], abs((x.bbox[0] + x.bbox[2]) / 2 - cx)))
                    if below:
                        first_row = [x for x in below if abs(x.bbox[1] - below[0].bbox[1]) < (below[0].bbox[3] - below[0].bbox[1])]
                        lab.append(min(first_row, key=lambda x: abs((x.bbox[0] + x.bbox[2]) / 2 - cx)).text.strip())
                m = re.search(r'(เลขที่|No\.?|Invoice\s*No\.?|เลขที่ใบกำกับ(?:ภาษี)?)\s*[:：#]?\s*$', b.text, re.I)
                head = re.match(r'^(?:เลขที่|เลขที|No\.?)\s*(?:\(No\.?\))?\s*[:：#]?\s*([A-Z0-9][A-Z0-9/.\-]{3,})$', b.text.strip(), re.I)
                if head and not V.NOT_DOC_LABEL.search(b.text[:head.start(1)]):
                    lab.append(head.group(1))
                elif m and not V.NOT_DOC_LABEL.search(b.text) and i + 1 < len(r.blocks) and V.is_id_like(r.blocks[i + 1].text.strip()):
                    lab.append(r.blocks[i + 1].text.strip())
        lab = [_digit_glyphs(t) for t in dict.fromkeys(lab) if re.search(r'\d{3}', t) and not V.tax_id_digits(t) and not DATE_LIKE.match(t)]
        if len(lab) == 1 and V.compact_id(lab[0]) != V.compact_id(cur or ''):
            V.put(rec, p, lab[0])
            changes.append(note(V.path_str(p), cur, lab[0], 'document_number_from_ocr_label', 'ocr+rule'))


DATE_LIKE = re.compile(r'^\s*\d{1,2}\s*[/.-]\s*\d{1,2}')


def _digit_glyphs(t):
    """IVB471001S -> IVB4710015: S/O/o read inside the digit run of a letters+digits number."""
    m = re.fullmatch(r'([A-Z]{1,4}[-/]?)(\d{4,}[SOo]\d*)', t)
    return m.group(1) + m.group(2).translate(str.maketrans('SOo', '500')) if m else t


PO_VALUE = re.compile(r'^\s*P\.?\s?O\b|^\s*PO[-#]', re.I)


def _merge_i(vlm, ocr):
    """Combine two readings of a code that differ only in its letter prefix, where one reads an I-like
    glyph as T or J and the other as the digit 1. A '1' cannot start a letter prefix in either reading's
    letter position, so the glyph is I. Returns the merged code or None."""
    if len(vlm) != len(ocr) or vlm == ocr:
        return None
    diff = [i for i, (x, y) in enumerate(zip(vlm, ocr)) if x != y]
    shared = next((i for i in range(len(ocr) - 2) if vlm[i:i + 3] == ocr[i:i + 3] and ocr[i:i + 3].isdigit()), len(ocr))
    out = list(vlm)
    for i in diff:
        if i >= shared or not all(c.isalpha() for c in vlm[:i]):
            return None
        pair = {vlm[i], ocr[i]}
        if '1' in pair and pair & set('TJIl'):
            out[i] = 'I'
        elif V.pattern_fix(vlm, ocr):
            return ocr
        else:
            return None
    merged = ''.join(out)
    return None if merged == vlm else merged


TAXNO_KEY = re.compile(r'^(tax_?(no|number)|tax_?invoice_?(no|number)|เลขที่ใบกำกับ(ภาษี)?)$', re.I)


def _on_page(code, page):
    """Every part of a composed code ("17/0-36" = book 17, number 0-36) is printed on the page."""
    text = ''.join(V.compact_id(b.text) for b in page.blocks)
    parts = [V.compact_id(p) for p in re.split(r'[/\s]+', code) if p.strip()]
    return bool(parts) and all(p and p in text for p in parts)


def _near_tax_id(v, known):
    """An all-digit value within two digit edits of a party's tax id: that id read with a digit lost or changed
    (010557047106 for 0105557047106). Document numbers that long never sit that close to a printed tax id."""
    if not (isinstance(v, str) and re.fullmatch(r'[\d\s-]+', v.strip())):
        return False
    d = re.sub(r'\D', '', v)
    return 10 <= len(d) <= 14 and any(abs(len(d) - len(k)) <= 2 and V.edit_distance(d, k) <= 2 for k in known)


def fix_number_is_tax_id(rec, page, rows, changes):
    """A document-number or tax-invoice-number field holding a party's tax id is certainly wrong: a document is
    never numbered with a 13-digit id printed on it. Use a sibling number field of the same record whose value
    is a code printed on the page (a single-number receipt/tax invoice uses one number for both); otherwise
    leave the field empty instead of keeping the tax id."""
    known = {d for d, _, _ in ocr_tax_ids(page, rows)}
    known |= {V.tax_id_digits(v) for p, v in V.header_paths(rec) if V.TAXID_KEY.search(str(p[-1]))} - {None}
    for h in [()] + [(k,) for k, v in rec.items() if isinstance(v, dict)]:
        node = V.get(rec, h) if h else rec
        keys = [k for k in node if isinstance(k, str) and (V.DOCNO_KEY.search(k) or TAXNO_KEY.search(k))]
        # Without a document-number field beside it, "TaxNo" is the party's taxpayer id (vendor/customer
        # master records), not a tax-invoice number: a tax id there is the expected value.
        if not any(V.DOCNO_KEY.search(k) for k in keys):
            continue
        bad = [k for k in keys if isinstance(node[k], str) and (V.tax_id_digits(node[k]) in known or _near_tax_id(node[k], known))]
        if not bad:
            continue
        good = [k for k in keys if k not in bad and isinstance(node[k], str) and node[k].strip()
                and not V.tax_id_digits(node[k]) and _on_page(node[k], page)]
        good.sort(key=lambda k: 0 if V.DOCNO_KEY.search(k) else 1)
        for k in bad:
            old = node[k]; new = node[good[0]] if good else None
            node[k] = new
            changes.append(note(V.path_str(h + (k,)), old, new,
                                'number_field_was_tax_id_used_' + good[0] if good else 'number_field_was_tax_id', 'ocr+rule'))


def _same_number_other_glyph(a, b):
    """Two readings of one code that differ only in I-like glyphs (I, T, J, 1, l) inside the letter prefix."""
    if not (isinstance(a, str) and isinstance(b, str)) or len(a) != len(b) or a == b:
        return False
    shared = next((i for i in range(len(a) - 2) if a[i:i + 3] == b[i:i + 3] and a[i:i + 3].isdigit()), len(a))
    return all(i < shared and {x, y} <= set('ITJ1l') for i, (x, y) in enumerate(zip(a, b)) if x != y)


def sync_tax_invoice_number(rec, page, changes, proven=()):
    """A tax-invoice number that reads the document number with another I-like glyph follows the document
    number when OCR backs the document number (an exact token, or OCR's '1' at that glyph)."""
    toks = [t for t, _ in _tokens(page)]
    for h in [()] + [(k,) for k, v in rec.items() if isinstance(v, dict)]:
        node = V.get(rec, h) if h else rec
        doc = next((node[k] for k in node if isinstance(k, str) and V.DOCNO_KEY.search(k) and isinstance(node[k], str)), None)
        for k in [k for k in node if isinstance(k, str) and TAXNO_KEY.search(k)]:
            tax = node[k]
            if not _same_number_other_glyph(doc, tax):
                continue
            backed = doc in proven or any(V.compact_id(t) == V.compact_id(doc) for t in toks) or any(_merge_i(tax, t) == doc for t in toks)
            if backed:
                node[k] = doc
                changes.append(note(V.path_str(h + (k,)), tax, doc, 'tax_invoice_number_follows_document_number', 'ocr+rule'))


def _prefix_letter_swap(a, b):
    """True when a and b differ only in one I/T/J/1/l character before the first digit run."""
    if len(a) != len(b):
        return False
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    first_digits = re.search(r'\d{3}', b)
    return len(diff) == 1 and (first_digits is None or diff[0] < first_digits.start()) and {a[diff[0]], b[diff[0]]} <= set('ITJ1l') and b[diff[0]] == 'I'


def _ocr_numbers(page):
    out = []
    for b in page.blocks:
        for n in V.numbers_in(b.text):
            out.append((n, b))
    return out


def _candidates(v, nums):
    """OCR numbers that are plausible re-readings of v."""
    if not V._num(v):
        return []
    dv = Decimal(str(v)); out = []
    for n, b in nums:
        if n == dv:
            continue
        if n * 1000 == dv or n == dv * 1000 or (n == n.to_integral() and False):
            out.append(n)
        elif abs(n) >= 1 and dv == dv.to_integral() and n.to_integral(rounding='ROUND_DOWN') == dv and n != dv:
            out.append(n)  # decimals dropped by the VLM (4667.25 read as 4667)
        elif V.digits_close(n, dv, 1) and len(re.sub(r'\D', '', str(n))) == len(re.sub(r'\D', '', str(dv))) and abs(n - dv) / max(abs(dv), 1) < Decimal('0.5'):
            out.append(n)
    return list(dict.fromkeys(out))


def fix_amounts(rec, page, rows, changes):
    nums = _ocr_numbers(page)
    on_page = {n for n, _ in nums}

    def present(v):
        return V._num(v) and Decimal(str(v)) in on_page

    def as_type(old, n):
        return int(n) if isinstance(old, int) and n == int(n) else float(n)
    # Summary equation
    eq = V.summary_equation(rec)
    if eq and not eq[1]:
        paths = eq[0]; vals = [V.get(rec, p) for p in paths]
        done = False
        for i, p in enumerate(paths):
            if present(vals[i]):
                continue
            for c in _candidates(vals[i], nums):
                trial = list(vals); trial[i] = float(c)
                if V._close(trial[0] + trial[1], trial[2]) and all(present(t) or j == i for j, t in enumerate(trial)):
                    V.put(rec, p, as_type(vals[i], c)); changes.append(note(V.path_str(p), vals[i], as_type(vals[i], c), 'amount_from_ocr_equation', 'ocr+rule'))
                    done = True; break
            if done:
                break
        if not done:  # two values misread the same way (e.g. both lost their decimals)
            fixed = list(vals); hits = []
            for i, p in enumerate(paths):
                if not present(vals[i]):
                    cs = _candidates(vals[i], nums)
                    if len(cs) == 1:
                        fixed[i] = float(cs[0]); hits.append(i)
            if hits and V._close(fixed[0] + fixed[1], fixed[2]) and all(present(f) for f in fixed):
                for i in hits:
                    V.put(rec, paths[i], as_type(vals[i], Decimal(str(fixed[i]))))
                    changes.append(note(V.path_str(paths[i]), vals[i], fixed[i], 'amount_from_ocr_equation', 'ocr+rule'))
    # Item rows
    total = None
    for holder in (rec.get('summary'), rec):
        if isinstance(holder, dict):
            total = next((holder[k] for k in holder if k.lower() in V.TOTAL_KEYS and V._num(holder[k])), total)
    for key, rows_ in ((k, v) for k, v in rec.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)):
        akey = next((k for k in rows_[0] if re.fullmatch(r'amount|line_?total|จำนวนเงิน', k, re.I)), None)
        if not akey:
            continue
        for i, row in enumerate(rows_):
            r = V.item_equation(row)
            a = row.get(akey)
            if V._num(a) and not present(a):
                for c in _candidates(a, nums):
                    ok = r is not None and abs(row[r[0]] * row[r[1]] - float(c)) <= max(0.011, float(c) * 0.0015)
                    if ok:
                        row[akey] = as_type(a, c)
                        changes.append(note(f'{key}[{i}].{akey}', a, row[akey], 'amount_from_ocr_qty_price', 'ocr+rule')); break
        if V._num(total):
            amounts = [x.get(akey) for x in rows_]
            if not V._close(sum(a for a in amounts if V._num(a)), total):
                ghost = [i for i, a in enumerate(amounts) if V._num(a) and a and not present(a) and not _candidates(a, nums)]
                rest = sum(a for j, a in enumerate(amounts) if V._num(a) and j not in ghost)
                if ghost and V._close(rest, total):
                    for i in ghost:
                        changes.append(note(f'{key}[{i}].{akey}', rows_[i][akey], None, 'item_amount_not_on_page', 'ocr+rule'))
                        rows_[i][akey] = None


AMOUNT_KEYS = {
    'sum': re.compile(r'^(sum_of_item_amount|sum_of_items?|items?_total)$', re.I),
    'disc': re.compile(r'^discount(_amount)?$', re.I),
    'before': re.compile(r'^(before_tax(_amount)?|amount_before_(tax|vat)|total_before_(tax|vat)|pre_?tax(_amount)?)$', re.I),
    'vat': re.compile(r'^(tax_amount|vat_amount|vat)$', re.I),
    'grand': re.compile(r'^(grand_total|total_including_vat|total_amount|net_debt_amount)$', re.I),
    'except': re.compile(r'^(except_tax_amount|exempt(_tax)?_amount|non_?vat_amount)$', re.I),
    'rate': re.compile(r'^(tax_rate|vat_rate)$', re.I),
}
AMOUNT_TEXT = re.compile(r'\s*-?\d[\d,]*(\.\d+)?\s*')


def _amount(v):
    if type(v) in (int, float):
        return Decimal(str(v))
    if isinstance(v, str) and AMOUNT_TEXT.fullmatch(v):
        return Decimal(v.replace(',', '').strip())
    return None


def _like(old, x, commas):
    """x written the way the caller's field was written (number, or text with the same decimals and separators)."""
    if not isinstance(old, str):
        return int(x) if isinstance(old, int) and x == int(x) else float(x)
    places = len(old.strip().split('.')[1]) if '.' in old else 2
    return f'{x:,.{places}f}' if commas else f'{x:.{places}f}'


def fix_before_tax(rec, page, changes):
    """A pre-tax amount that breaks before-tax + VAT (+ exempt) = total is grand total - VAT when that value is
    proven twice: VAT is the tax rate of it, and it equals item sum - discount or is printed on the page. An
    exempt amount that then has no room in the total is 0."""
    on_page = {n for n, _ in _ocr_numbers(page)} if page is not None else set()
    for h in [()] + [(k,) for k, v in rec.items() if isinstance(v, dict)]:
        node = V.get(rec, h) if h else rec
        keys = {}
        for name, rx in AMOUNT_KEYS.items():
            found = [k for k in node if isinstance(k, str) and rx.search(k)]
            if name == 'grand':
                found.sort(key=lambda k: 0 if k.lower() != 'total_amount' else 1)
            if found:
                keys[name] = found[0]
        if not {'before', 'vat', 'grand'} <= keys.keys():
            continue
        val = {n: _amount(node[k]) for n, k in keys.items()}
        g, vat, b = val['grand'], val['vat'], val['before']
        if g is None or vat is None or vat <= 0 or (b is not None and b < 0):
            continue
        e = val.get('except') or Decimal(0)
        if b is not None and abs(b + vat + e - g) <= Decimal('0.011'):
            continue
        rate = val.get('rate') if val.get('rate') not in (None, Decimal(0)) else Decimal(7)
        x = g - vat
        if x <= 0 or abs((x * rate / 100).quantize(Decimal('0.01')) - vat) > Decimal('0.021'):
            continue
        s, d = val.get('sum'), val.get('disc') or Decimal(0)
        if not ((s is not None and abs(s - d - x) <= Decimal('0.011')) or x in on_page):
            continue
        commas = any(isinstance(node[k], str) and ',' in node[k] for k in keys.values())
        if b is None or abs(b - x) > Decimal('0.011'):
            new = _like(node[keys['before']], x, commas)
            changes.append(note(V.path_str(h + (keys['before'],)), node[keys['before']], new, 'before_tax_from_total_minus_vat', 'rule'))
            node[keys['before']] = new
        if 'except' in keys and e != 0:
            new = _like(node[keys['except']], Decimal(0), commas)
            changes.append(note(V.path_str(h + (keys['except'],)), node[keys['except']], new, 'exempt_amount_no_room_in_total', 'rule'))
            node[keys['except']] = new


def fix_id_separators(rec, changes):
    """A tax id or customer code printed with spaces or dashes (3 1018 00812 46 2) is returned as 13 digits."""
    for p, v in list(V.header_paths(rec)):
        if not (V.TAXID_KEY.search(str(p[-1])) or AR_KEY.search(str(p[-1]))) or not isinstance(v, str):
            continue
        if re.fullmatch(r'[\d\s-]+', v.strip()) and len(re.sub(r'\D', '', v)) == 13 and re.search(r'[\s-]', v.strip()):
            new = re.sub(r'\D', '', v)
            V.put(rec, p, new)
            changes.append(note(V.path_str(p), v, new, 'tax_id_separators_removed', 'rule'))


DOC_LABEL_FUZZY = re.compile(r'^\s*(?:เล\S{0,4}ที|no\.?)', re.I)


def crop_tax_ids(rec, page, rows, changes, read):
    """An empty or invalid party tax id while OCR shows a 12-14 digit run beside a tax-id label that fails the
    check digit: re-read that block; accept a candidate with a valid check digit, within 2 digits of the OCR
    reading, and not the other party's id."""
    paths = _party_paths(rec)
    cur = {k: V.tax_id_digits(V.get(rec, p)) for k, p in paths.items()}
    empty = [k for k in paths if not cur[k]]
    if len(empty) != 1:
        return
    side = empty[0]; other = next((cur[k] for k in cur if k != side), None)
    for b in page.blocks:
        if not TAX_LABEL.search(b.text):
            continue
        for m in re.finditer(r'\(?\d[\d\s-]{9,20}\d', b.text):
            d = re.sub(r'\D', '', m.group())
            if not 12 <= len(d) <= 14 or V.valid_tax_id(d):
                continue
            for c in read(b, 'เลขประจำตัวผู้เสียภาษี 13 หลักในบรรทัดนี้'):
                got = re.sub(r'\D', '', c)
                if V.valid_tax_id(got) and got != other and V.digits_close(got, d, 2):
                    old = V.get(rec, paths[side]); V.put(rec, paths[side], got)
                    changes.append(note(V.path_str(paths[side]), old, got, 'tax_id_crop_reread_checksum', 'vlm_candidate+rule'))
                    return


def crop_document_number(rec, page, rows, changes, read):
    """Re-read the document number from its OCR block when (a) OCR shows a Thai-letter prefix + digits the VLM
    lost or replaced, or (b) the value is one letter + digits (a clipped first letter is common). Accept only a
    candidate with the same digits and a letter prefix (a), or one restored leading letter (b)."""
    for p, v in V.header_paths(rec):
        if not V.DOCNO_KEY.search(str(p[-1])):
            continue
        cur = v if isinstance(v, str) else ''
        for b in page.blocks:
            # Thai-letter prefixes only, and only when the VLM value has no letter prefix of its own.
            m = re.search(r'([ก-ฮ])\s?(\d{10,})\s*$', b.text)
            if not (m and DOC_LABEL_FUZZY.search(b.text)) or re.match(r'\s*[A-Za-zก-ฮ]', cur):
                continue
            if cur and not (re.sub(r'\D', '', cur).endswith(m.group(2)) or not re.search(r'\d{6}', cur)):
                continue
            digits = m.group(2)
            for c in read(b, 'เลขที่เอกสารในบรรทัดนี้ (ตัวอักษรไทยหรืออังกฤษนำหน้าและตัวเลขทุกหลัก)'):
                t = re.search(r'([ก-ฮ])\s?(\d{10,})', c)
                if t and t.group(2) == digits:
                    new = t.group(1) + digits
                    if new != cur:
                        V.put(rec, p, new)
                        changes.append(note(V.path_str(p), v, new, 'document_number_crop_prefix_with_ocr_digits', 'vlm_candidate+rule'))
                    return
            return
        if re.fullmatch(r'[A-Z]\d{6,}', cur):
            e = V.locate(cur, page, rows)
            b = next((x for x in page.blocks if x.id in e['blocks']), None)
            if b is None:
                return
            for c in read(b, 'เลขที่เอกสารในบรรทัดนี้ (ตัวอักษรนำหน้าทุกตัวและตัวเลข)'):
                for t in re.findall(r'[A-Z]{1,4}\d{6,}', c.upper()):
                    if V.pattern_fix(cur, t) == 'leading_character_restored':
                        V.put(rec, p, t)
                        changes.append(note(V.path_str(p), cur, t, 'leading_character_restored', 'vlm_candidate+rule'))
                        return
        return


def verify(rec, page, enabled_rules=('tax', 'doc', 'amount'), read=None, prior=(), task='', own_ids=()):
    """Apply OCR-proved fixes to one page result in place; return the change notes.
    read(block, what) -> candidate strings from a VLM crop read (None: no crop reads).
    prior: change notes already applied to this page by earlier rules (their values count as proven)."""
    if not isinstance(rec, dict) or page is None or not page.blocks:
        return []
    rows = group_rows(page.blocks)
    changes = []
    if 'tax' in enabled_rules:
        fix_tax_id_copied_from_task(rec, page, rows, changes, task)
        fix_buyer_id_is_issuer(rec, page, rows, changes, read)
        fix_tax_ids(rec, page, rows, changes)
        fix_seller_is_own(rec, page, rows, changes, set(own_ids or ()))
        if read and os.getenv('V2_SELLER_BLOCK', '1') != '0':
            fix_seller_party(rec, page, rows, changes, read)
        if read and os.getenv('V2_BUYER_ID_REREAD', '1') != '0':
            reread_empty_buyer_id(rec, page, rows, changes, read)
        fix_sides_by_buyer_box(rec, page, rows, changes)
        fix_same_id_both_parties(rec, page, rows, changes)
        repair_invalid_buyer_id(rec, page, rows, changes, read)
        clear_address_that_is_tax_id_line(rec, changes)
        fix_ar_code(rec, changes, page, rows)
        if read:
            crop_tax_ids(rec, page, rows, changes, read)
        fix_id_separators(rec, changes)
    if 'doc' in enabled_rules:
        fix_number_is_tax_id(rec, page, rows, changes)
        if read:
            refill_document_number(rec, page, rows, changes, read, task)
        fix_document_number(rec, page, rows, changes)
        add_book_number(rec, page, rows, changes, task, read)
        proven = {c.get('to') for c in list(prior) + changes if isinstance(c.get('to'), str) and 'document_number' in str(c.get('reason'))}
        sync_tax_invoice_number(rec, page, changes, proven)
        if read:
            crop_document_number(rec, page, rows, changes, read)
        fix_number_pattern(rec, page, changes, read, task)
        fix_odd_year(rec, page, rows, changes, read)
    if 'tax' in enabled_rules:  # names after the number rules: those get the crop-read budget first
        fix_master_record(rec, page, rows, changes, read, task, own_ids)
        fix_buyer_name(rec, page, rows, changes, read)
    if 'amount' in enabled_rules:
        fix_amounts(rec, page, rows, changes)
        fix_before_tax(rec, page, changes)
        fix_free_rows(rec, page, rows, changes)
        if os.getenv('V2_LINE_QTY', '1') != '0':
            fix_line_quantity(rec, page, changes)
    return changes


HIDDEN_SELLER = '_seller_tax_id'
HIDDEN_HINT = ('\n\n(คำสั่งระบบ) ' + HIDDEN_SELLER + ' คือเลขประจำตัวผู้เสียภาษี 13 หลักของผู้ขาย/ผู้ออกเอกสาร ซึ่งพิมพ์คู่กับชื่อหรือที่อยู่ผู้ขาย'
               'บนหัวกระดาษ หรืออยู่ใต้ชื่อเอกสาร «ใบกำกับภาษี» นอกกรอบลูกค้า เลขของผู้ซื้ออยู่ในกรอบลูกค้า (นามผู้ซื้อ / ลูกค้า / '
               'ได้รับเงินจาก / SOLD TO) บางแบบพิมพ์ไว้บรรทัดบนสุดของกรอบ บางแบบบรรทัดล่างสุด ห้ามใช้เลขผู้ขายในช่องของผู้ซื้อ '
               'และ ' + HIDDEN_SELLER + ' ต้องต่างจากเลขของผู้ซื้อ')


def add_hidden_seller(task, schema):
    """When the caller's schema has a buyer tax-id field but no seller one, add a hidden seller key next to it.
    Naming the seller's id separately stops the VLM from putting it in the buyer field, and gives the OCR rules
    the other party's id. Returns (task, schema, holder path or None); strip_hidden removes the key again."""
    def walk(node, path):
        props = node.get('properties') if node.get('type') == 'object' else None
        if not props:
            return None
        keys = list(props)
        if any(V.TAXID_KEY.search(k) and V.BUYER_KEY.search(k) for k in keys) and not any(V.TAXID_KEY.search(k) and V.SELLER_KEY.search(k) for k in keys):
            return path
        for k in keys:
            if props[k].get('type') == 'object':
                found = walk(props[k], path + (k,))
                if found is not None:
                    return found
        return None
    holder = walk(schema, ())
    if holder is None or os.getenv('V2_HIDDEN_SELLER', '1') == '0':
        return task, schema, None
    import copy
    new = copy.deepcopy(schema)
    node = new
    for k in holder:
        node = node['properties'][k]
    node['properties'][HIDDEN_SELLER] = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    node['required'] = list(node['properties'])
    # The hint goes first: callers often end their task with the rules that must win, and those stay last.
    return HIDDEN_HINT.strip() + '\n\n' + task, new, holder


HIDDEN_BUYER = ('_buyer_tax_id', '_buyer_name', '_buyer_address')
BUYER_HINT = ('\n\n(คำสั่งระบบ) ช่อง seller_* คือข้อมูลของผู้ขาย/ผู้ออกใบกำกับภาษีเท่านั้น ข้อมูลของผู้ซื้อ (ในกรอบ ชื่อลูกค้า / ผู้ซื้อ / '
              'NAME/ADDRESS / CUSTOMER / SOLD TO) ให้ใส่ที่ ' + ', '.join(HIDDEN_BUYER) + ' ห้ามใส่ในช่อง seller_* '
              'และ seller_tax_id ต้องต่างจาก ' + HIDDEN_BUYER[0] + ' '
              'doc_no และ tax_no คือเลขในช่อง «เลขที่ / NO. / Invoice No.» ของใบกำกับภาษีใบนี้เอง ไม่ใช่ «อ้างถึงเลขที่ / REFERENCE NO. / P.O. / ใบสั่งซื้อ»')


def add_hidden_buyer(task, schema):
    """The mirror of add_hidden_seller, for a purchase schema that has a seller tax-id field but no buyer one: hidden
    buyer id/name/address keys beside it. With a slot of its own the VLM stops writing the buyer's (our customer's) id,
    name and address into the seller fields, and the OCR rules get both parties' ids. Returns (task, schema, holder or None)."""
    def walk(node, path):
        props = node.get('properties') if node.get('type') == 'object' else None
        if not props:
            return None
        keys = list(props)
        if any(V.TAXID_KEY.search(k) and V.SELLER_KEY.search(k) for k in keys) and not any(V.TAXID_KEY.search(k) and V.BUYER_KEY.search(k) for k in keys):
            return path
        for k in keys:
            if props[k].get('type') == 'object':
                found = walk(props[k], path + (k,))
                if found is not None:
                    return found
        return None
    holder = walk(schema, ())
    if holder is None or os.getenv('V2_HIDDEN_BUYER', '1') == '0':
        return task, schema, None
    import copy
    new = copy.deepcopy(schema)
    node = new
    for k in holder:
        node = node['properties'][k]
    for k in HIDDEN_BUYER:
        node['properties'][k] = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    node['required'] = list(node['properties'])
    return BUYER_HINT.strip() + '\n\n' + task, new, holder


def strip_hidden(rec, holder):
    if holder is None or not isinstance(rec, dict):
        return
    node = rec
    for k in holder:
        node = node.get(k) if isinstance(node, dict) else None
    if isinstance(node, dict):
        for k in (HIDDEN_SELLER,) + HIDDEN_BUYER:
            node.pop(k, None)


AP_KEY = re.compile(r'^(ap|vendor|supplier|creditor)_?code$', re.I)


CUSTOMER_CODE_LABEL = re.compile(r'รหัสลูกค้า|customer\s*(no|code|id|number)|cust\.?\s*(no|code)', re.I)


def _is_customer_code(value, page):
    """The value is printed as the buyer's customer number: in a block with a «รหัสลูกค้า / CUSTOMER NO.» label, or under or
    beside a block that is that label."""
    v = V.compact_id(value)
    if len(v) < 3 or V.tax_id_digits(value):
        return False
    for b in page.blocks:
        if v not in V.compact_id(b.text):
            continue
        if CUSTOMER_CODE_LABEL.search(b.text):
            return True
        h = b.bbox[3] - b.bbox[1]
        for lb in page.blocks:
            if lb is b or not CUSTOMER_CODE_LABEL.search(lb.text):
                continue
            same_col = min(lb.bbox[2], b.bbox[2]) - max(lb.bbox[0], b.bbox[0]) > 0.3 * min(lb.bbox[2] - lb.bbox[0], b.bbox[2] - b.bbox[0])
            above = 0 <= b.bbox[1] - lb.bbox[3] <= 2 * h and same_col
            beside = abs((lb.bbox[1] + lb.bbox[3]) / 2 - (b.bbox[1] + b.bbox[3]) / 2) < h and 0 <= b.bbox[0] - lb.bbox[2] <= 3 * h
            if above or beside:
                return True
    return False


def fix_seller_is_own(rec, page, rows, changes, own_ids):
    """On a purchase document the seller's tax id is never one of the company's own (the issuer ids it uses on its sales
    invoices): that id is the buyer's, printed in the customer box. The seller's is the one other valid id on the page.
    The creditor code that copied the wrong id follows. When no other id can be read, the field is left empty: an empty
    seller id is seen and fixed by hand, the company's own id would post the bill to the company itself."""
    if not own_ids:
        return
    sp = _party_paths(rec).get('seller')
    if sp is None:
        return
    old = V.get(rec, sp)
    cur = V.tax_id_digits(old)
    if cur in own_ids:
        others = {d for d, _, _ in ocr_tax_ids(page, rows) if d not in own_ids}
        if len(others) > 1:
            return
        new = others.pop() if others else None
        reason = 'seller_tax_id_was_own_id' if new else 'seller_tax_id_was_own_id_seller_unreadable'
        V.put(rec, sp, new)
        changes.append(note(V.path_str(sp), old, new, reason, 'ocr+rule'))
        for p, v in list(V.header_paths(rec)):
            if str(p[-1]) == HIDDEN_BUYER[0] and not v:
                V.put(rec, p, cur)
    else:
        new, reason = cur, 'creditor_code_was_own_id'
    # A creditor code holding one of the company's own ids (or that id with a digit lost or changed) is the seller's id
    # (the code defaults to it); so is an empty one, once the seller's id is known.
    for p, v in list(V.header_paths(rec)):
        if p == sp or not AP_KEY.search(str(p[-1])):
            continue
        if V.tax_id_digits(v) in own_ids or _near_tax_id(v, own_ids):
            V.put(rec, p, new)
            changes.append(note(V.path_str(p), v, new, reason, 'ocr+rule'))
        elif new and isinstance(v, str) and _is_customer_code(v, page):
            V.put(rec, p, new)  # the code the seller gave the buyer («รหัสลูกค้า»), not a creditor code
            changes.append(note(V.path_str(p), v, new, 'creditor_code_was_customer_code', 'ocr+rule'))
        elif new and (v is None or (isinstance(v, str) and not v.strip())):
            V.put(rec, p, new)
            changes.append(note(V.path_str(p), v, new, 'creditor_code_defaults_to_seller_tax_id', 'rule'))


SELLER_NAME_KEY = re.compile(r'^(seller|vendor|supplier|creditor)_?name$', re.I)
SELLER_ADDR_KEY = re.compile(r'^(seller|vendor|supplier|creditor)_?address$', re.I)
CONTACT_LINE = re.compile(r'โทร|tel\b|fax|แฟกซ์|e-?mail|อีเมล|เลขประจำตัว|tax\s*id|สถานประกอบการ|สาขา|รหัสที่ออก|www\.', re.I)


def seller_block(page, rows, seller_id):
    """(name lines, address lines, bbox) of the party block printed above the seller's tax-id line: the lines stacked
    directly over it that share its horizontal span (company name, address, phone, then the id). None when the id line
    or a company name in that stack cannot be found."""
    idb = next((b for d, b, _ in ocr_tax_ids(page, rows) if d == seller_id), None)
    if idb is None:
        return None
    lh = max(1, idb.bbox[3] - idb.bbox[1])
    iw = idb.bbox[2] - idb.bbox[0]

    def shares_span(b):
        return min(b.bbox[2], idb.bbox[2]) - max(b.bbox[0], idb.bbox[0]) > 0.3 * min(b.bbox[2] - b.bbox[0], iw)
    above = sorted((b for b in page.blocks if b is not idb and b.bbox[3] <= idb.bbox[3] and shares_span(b)), key=lambda b: -b.bbox[3])
    stack, top = [], idb.bbox[1]
    for b in above:
        if top - b.bbox[3] <= 1.2 * lh:
            stack.append(b)
            top = min(top, b.bbox[1])
    stack.sort(key=lambda b: b.bbox[1])
    names = [b for b in stack if (PARTY_NAME.match(b.text) or COMPANY.search(b.text)) and not CONTACT_LINE.search(b.text)]
    if not names:
        return None
    first = names[0]
    addr = [b for b in stack if b.bbox[1] > first.bbox[1] and b not in names and not CONTACT_LINE.search(b.text)]
    box = (min(b.bbox[0] for b in stack + [idb]) - lh, max(0, min(b.bbox[1] for b in stack) - 0.5 * lh), max(b.bbox[2] for b in stack + [idb]) + lh, idb.bbox[3] + 0.5 * lh)
    return [b.text.strip() for b in names], [b.text.strip() for b in addr], box


def fix_seller_party(rec, page, rows, changes, read):
    """The seller's name and address are the party block printed over the seller's own tax-id line.
    The block is read again from a crop (larger and tighter than the page read, which mixes up the buyer's box and
    invents districts). The crop's address replaces the page reading when it agrees with the OCR text of the block;
    a seller name that matches none of the block's lines (a logo like «SCGP», a form label) is replaced by the crop's
    name when that agrees with a line of the block, else by the block's own company line."""
    paths = {k: p for p, v in V.header_paths(rec) for k, rx in (('sid', V.TAXID_KEY), ('name', SELLER_NAME_KEY), ('addr', SELLER_ADDR_KEY))
             if rx.search(str(p[-1])) and (k != 'sid' or V.SELLER_KEY.search(' '.join(map(str, p))))}
    sid = V.tax_id_digits(V.get(rec, paths['sid'])) if 'sid' in paths else None
    if not sid or not ({'name', 'addr'} & set(paths)):
        return
    blk = seller_block(page, rows, sid)
    if blk is None:
        return
    names, addr, box = blk
    cur_name = V.get(rec, paths['name']) if 'name' in paths else None
    cur_addr = V.get(rec, paths['addr']) if 'addr' in paths else None
    addr_text = ' '.join(addr)
    bad_name = 'name' in paths and (not isinstance(cur_name, str) or not cur_name.strip() or max(_sim(cur_name, n) for n in names + addr) < 0.6)
    want_addr = 'addr' in paths and bool(addr_text)
    if not (bad_name or want_addr):
        return
    got = {}
    if read is not None:
        from .v2_output_shape import object_shape
        opt = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
        r = read(None, 'ชื่อบริษัทผู้ขายและที่อยู่ของผู้ขายในกล่องนี้ (name = ชื่อนิติบุคคลบรรทัดบนสุด ไม่ใช่โลโก้, address = ที่อยู่ ไม่รวมเบอร์โทร อีเมล และเลขผู้เสียภาษี) '
                       'คัดลอกตามที่พิมพ์', bbox=box, schema=object_shape({'name': opt, 'address': opt})) or {}
        got = r if isinstance(r, dict) else {}
    if bad_name:
        n = got.get('name') if isinstance(got.get('name'), str) else ''
        agrees = bool(n.strip()) and max(_sim(n, x) for x in names) >= 0.7
        new = n.strip() if agrees else names[0]
        if new != cur_name:
            V.put(rec, paths['name'], new)
            changes.append(note(V.path_str(paths['name']), cur_name, new, 'seller_name_from_seller_block', 'ocr+vlm_crop' if agrees else 'ocr+rule'))
    if want_addr:
        a = got.get('address') if isinstance(got.get('address'), str) else ''
        if a.strip() and _sim(a, addr_text) >= 0.6 and a.strip() != cur_addr:
            V.put(rec, paths['addr'], a.strip())
            changes.append(note(V.path_str(paths['addr']), cur_addr, a.strip(), 'seller_address_from_seller_block', 'ocr+vlm_crop'))


BUYER_ADDR_KEY = re.compile(r'^(buyer|customer|ar|debtor)_?(bill_?)?address$', re.I)


def clear_address_that_is_tax_id_line(rec, changes):
    """A buyer address holding a valid 13-digit tax id is the «เลขประจำตัวผู้เสียภาษี … สำนักงานใหญ่» line read in place of
    the address (a faded copy prints the address too faintly). Empty is better than that line: the customer registry
    fills a known address afterwards."""
    for p, v in list(V.header_paths(rec)):
        if not BUYER_ADDR_KEY.search(str(p[-1])) or not isinstance(v, str):
            continue
        if any(V.valid_tax_id(re.sub(r'\D', '', m.group())) for m in re.finditer(r'\d[\d\s-]{11,16}\d', v)):
            V.put(rec, p, None)
            changes.append(note(V.path_str(p), v, None, 'buyer_address_was_tax_id_line_cleared', 'rule'))


def repair_invalid_buyer_id(rec, page, rows, changes, read=None):
    """The buyer tax id the VLM gave has 13 digits and fails the check digit: one digit was misread (0105533028271 for
    0105553028271, 0105546891044 for 0105546091044). OCR beside the buyer's tax-id label shows the same number with a
    scan line or a bracket through it, so its digits are close but not always valid. The fix is the one valid id that is
    one digit from the VLM reading and within 2 edits of OCR's. When two such ids tie, a crop re-read of the label block
    picks between them; with no re-read the value is left for the user. The AR code that copied the bad id follows."""
    paths = _party_paths(rec)
    bp = paths.get('buyer')
    if bp is None:
        return
    old = V.get(rec, bp)
    d = re.sub(r'\D', '', old) if isinstance(old, str) and re.fullmatch(r'[\d\s-]+', old.strip()) else ''
    if len(d) != 13 or V.valid_tax_id(d):
        return
    others = {V.tax_id_digits(V.get(rec, p)) for k, p in paths.items() if k != 'buyer'} - {None}
    evidence = []
    for b in page.blocks:
        if not TAX_LABEL.search(b.text):
            continue
        tail = re.split(r'ภาษีอากร|ภาษี|ผู้เสีย', b.text)[-1]
        ev = re.sub(r'\D', '', tail.split('สาขา')[0])
        if 11 <= len(ev) <= 14 and not any(V.digits_close(ev, o, 2) for o in others) and V.digits_close(ev, d, 2):
            evidence.append((ev, b))
    if len(evidence) != 1:
        return
    ev, blk = evidence[0]
    cands = [c for c in (d[:i] + x + d[i + 1:] for i in range(13) for x in '0123456789' if x != d[i])
             if V.valid_tax_id(c) and V.digits_close(c, ev, 2) and c not in others]
    if V.valid_tax_id(ev) and ev not in others:
        cands = [ev]
    if len(cands) > 1 and read is not None:
        got = {re.sub(r'\D', '', c) for c in read(blk, 'เลขประจำตัวผู้เสียภาษี 13 หลักในบรรทัดนี้') if isinstance(c, str)}
        cands = [c for c in cands if c in got]
    if len(cands) != 1:
        return
    new = cands[0]
    V.put(rec, bp, new)
    changes.append(note(V.path_str(bp), old, new, 'buyer_tax_id_check_digit_repaired_from_ocr', 'ocr+rule'))
    for p, v in list(V.header_paths(rec)):
        if p != bp and AR_KEY.search(str(p[-1])) and isinstance(v, str) and re.sub(r'\D', '', v) == d:
            V.put(rec, p, new)
            changes.append(note(V.path_str(p), v, new, 'ar_code_follows_buyer_tax_id', 'rule'))


def fix_ar_code(rec, changes, page=None, rows=None):
    """An AR/customer code holding the seller's tax id, while the buyer's valid id is known, is the buyer's id.
    The seller's id is the record's seller value, or else the one other valid id printed on the page."""
    paths = _party_paths(rec)
    if 'buyer' not in paths:
        return
    b = V.tax_id_digits(V.get(rec, paths['buyer']))
    s = V.tax_id_digits(V.get(rec, paths['seller'])) if 'seller' in paths else None
    if (not s or s == b) and page is not None and b:
        others = [d for d, _, k in ocr_tax_ids(page, rows) if d != b and k != 'repaired']
        s = others[0] if len(others) == 1 else None
    if b:  # a code that is the buyer's id with a digit misread (fails the check digit) is that id
        for p, v in list(V.header_paths(rec)):
            if AR_KEY.search(str(p[-1])) and isinstance(v, str) and re.fullmatch(r'[\d\s-]+', v.strip()) and v.strip() != b \
                    and not V.valid_tax_id(re.sub(r'\D', '', v)) and V.digits_close(v, b, 1):
                V.put(rec, p, b)
                changes.append(note(V.path_str(p), v, b, 'ar_code_follows_buyer_tax_id', 'rule'))
    if not s or not b or s == b:
        return
    for p, v in list(V.header_paths(rec)):
        if AR_KEY.search(str(p[-1])) and isinstance(v, str) and V.tax_id_digits(v) == s:
            V.put(rec, p, b)
            changes.append(note(V.path_str(p), v, b, 'customer_code_was_seller_tax_id', 'ocr+rule'))


def fix_same_id_both_parties(rec, page, rows, changes):
    """The VLM gave one id to both seller and buyer. With exactly one other valid id on the page, that one is
    the buyer's when the layout says so: it is on the half of the page with the customer labels, or the shared
    id is printed above the first customer label and the other id below it."""
    paths = _party_paths(rec)
    if 'seller' not in paths or 'buyer' not in paths:
        return
    x = V.tax_id_digits(V.get(rec, paths['seller']))
    if not x or V.tax_id_digits(V.get(rec, paths['buyer'])) != x:
        return
    ids = [(d, b) for d, b, k in ocr_tax_ids(page, rows) if k != 'repaired']
    bx = next((b for d, b in ids if d == x), None)
    others = [(d, b) for d, b in ids if d != x]
    if bx is None or len(others) != 1:
        return
    y, by = others[0]
    labels = [b for b in page.blocks if BUYER_BOX.search(b.text) and not RUN12.search(b.text)]
    if not labels:
        return
    half = lambda b: (b.bbox[0] + b.bbox[2]) / 2 > page.width / 2
    sides = {half(b) for b in labels}
    first = min(b.bbox[1] for b in labels)
    ok = (len(sides) == 1 and half(by) in sides and half(bx) not in sides) or (bx.bbox[3] <= first and by.bbox[1] >= first)
    if ok:
        old = V.get(rec, paths['buyer']); V.put(rec, paths['buyer'], y)
        changes.append(note(V.path_str(paths['buyer']), old, y, 'buyer_tax_id_was_the_seller_id', 'ocr+rule'))


DOCNO_LABEL = re.compile(r'^(เลขที่|no\.?|เลขที|เลขท)$', re.I)


def docno_box(page):
    """The cell of the printed «เลขที่»/NO. label and the value beside or below it, as a bbox; None without such a label.
    Only labels in the right half and top third count (where Thai forms print the number); the box is the label row
    widened to the page edge, so the seller's tax id box above and the date box below stay out of the crop."""
    labels = [b for b in page.blocks if DOCNO_LABEL.fullmatch(b.text.strip())
              and b.bbox[0] > page.width * 0.45 and b.bbox[3] < page.height * 0.32]
    if not labels:
        return None
    x0 = min(b.bbox[0] for b in labels)
    y0 = min(b.bbox[1] for b in labels)
    y1 = max(b.bbox[3] for b in labels)
    return (max(0, x0 - page.width * 0.01), max(0, y0 - page.height * 0.012), page.width, y1 + page.height * 0.012)


_I_LIKE = str.maketrans({'T': 'I', 'l': 'I', '|': 'I'})


def _cell_block(value, page, box, slack=3):
    """The OCR block in the header cell that reads like the value, give or take the glyphs it misreads on faint print
    (IVB-710008 for IVB4710008): within `slack` edits, I, T and l counted as one glyph. None unless the value has a
    letter prefix and a long digit run, so a short or bare-digit value cannot match by chance."""
    v = V.compact_id(value).translate(_I_LIKE)
    if len(v) < 8 or not re.match(r'^[A-Za-zก-ฮ]{1,4}', v) or len(re.findall(r'\d', v)) < 5:
        return None
    best = None
    for b in page.blocks:
        cx, cy = (b.bbox[0] + b.bbox[2]) / 2, (b.bbox[1] + b.bbox[3]) / 2
        if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
            t = V.compact_id(b.text).translate(_I_LIKE)
            d = V.edit_distance(v, t) if len(t) >= 6 else None
            if d is not None and d <= slack and (best is None or d < best[0]):
                best = (d, b)
    return best[1] if best else None


def _digits_disagree(value, block):
    """OCR and the VLM read the same shape (same letters, same length) and differ in a digit: one of them misread a digit
    that is printed. Faint print drops or garbles glyphs, which changes the length or the letters, not one clean digit."""
    a, b = V.compact_id(value).translate(_I_LIKE), V.compact_id(block.text).translate(_I_LIKE)
    ma, mb = re.fullmatch(r'([A-Z]{2,5})(\d{5,})', a), re.fullmatch(r'([A-Z]{2,5})(\d{5,})', b)
    return bool(ma and mb and ma.group(1) == mb.group(1) and len(ma.group(2)) == len(mb.group(2)) and ma.group(2) != mb.group(2))


def refill_document_number(rec, page, rows, changes, read, task=''):
    """A document number that is empty, or was cleared because the VLM put a tax id there, is re-read from a crop of the page header
    (book number and number, the right half and top third, where Thai forms print «เล่มที่»/«เลขที่»).
    Accepted only when every part of the reading is printed on the page per OCR and it is not a tax id.
    Tax-invoice numbers cleared for the same reason take the same value (the VLM had meant to fill them).
    The first read is a tight crop of the «เลขที่»/NO. cell, which keeps the seller's tax id out of the picture; faint carbon-copy
    print that OCR misreads by a glyph or two is accepted when the OCR block in that cell is close to the reading."""
    cleared = [c['field'] for c in changes if c.get('reason') == 'number_field_was_tax_id']
    targets = [p for p, v in V.header_paths(rec) if V.DOCNO_KEY.search(str(p[-1]))
               and (V.path_str(p) in cleared or v is None or (isinstance(v, str) and not v.strip()))]
    if not targets or read is None:
        return
    from .v2_output_shape import object_shape
    opt = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    wide = (page.width * 0.45, 0, page.width, page.height * 0.32)
    cell = docno_box(page)
    value = ''
    attempts = ([(cell, object_shape({'number': opt}), 'ค่าในช่องหลังป้าย «เลขที่» / No. ของเอกสารนี้ (ตัวอักษรนำหน้าและตัวเลขทั้งหมด) ไม่ใช่เลขประจำตัวผู้เสียภาษี 13 หลัก ไม่ใช่วันที่ และไม่ใช่เลขใบสั่งซื้อ')] if cell else []) \
        + [(wide, object_shape({'book_no': opt, 'number': opt}),
            'เลขที่ของเอกสารนี้ในหัวกระดาษ: book_no คือค่าหลังป้าย «เล่มที่» (ถ้าไม่มีให้ null) number คือค่าหลังป้าย «เลขที่» / No. '
            'ไม่ใช่เลขประจำตัวผู้เสียภาษี 13 หลัก ไม่ใช่วันที่ และไม่ใช่เลขใบสั่งซื้อ')]
    for bbox, sub, ask in attempts:
        r = read(None, ask, bbox=bbox, schema=sub) or {}
        if not isinstance(r, dict):
            r = {}
        num = (r.get('number') or '').strip() if isinstance(r.get('number'), str) else ''
        book = (r.get('book_no') or '').strip() if isinstance(r.get('book_no'), str) else ''
        if not num or len(re.sub(r'\D', '', num)) >= 13 or not re.search(r'\d', num) or V.DATE.fullmatch(num):
            continue
        cand = f'{book}/{num}' if book and 'เล่มที่' in (task or '') else num
        if _on_page(cand, page):
            value = cand
            break
        blk = _cell_block(cand, page, cell) if bbox is cell else None
        if blk is None:
            continue
        if _digits_disagree(cand, blk):
            # A clean OCR reading of the cell with other digits than the VLM: the VLM misread a digit. Take OCR's reading
            # when it is confident, and leave the field empty otherwise (empty is seen and fixed; a wrong number is not).
            if (blk.confidence or 0) >= 0.8:
                value = blk.text.strip()
                break
            continue
        value = cand
        break
    if not value:
        return
    for p in targets:
        V.put(rec, p, value)
        changes.append(note(V.path_str(p), None, value, 'document_number_crop_reread_after_tax_id' if V.path_str(p) in cleared
                            else 'document_number_crop_reread_empty', 'vlm_candidate+rule'))
        holder = p[:-1]
        node = V.get(rec, holder) if holder else rec
        for k in [k for k in node if isinstance(k, str) and TAXNO_KEY.search(k)]:
            if V.path_str(holder + (k,)) in cleared and node[k] is None:
                node[k] = value
                changes.append(note(V.path_str(holder + (k,)), None, value, 'tax_invoice_number_follows_document_number', 'vlm_candidate+rule'))


BUYER_NAME_KEY = re.compile(r'^(buyer|customer|client)_?name$', re.I)
NAME_LEAF = re.compile(r'^name(_?th|_?en)?$', re.I)


def _is_buyer_name(p):
    """A flat buyer_name key, or a name inside a buyer/customer object (e.g. buyer.name, customer.name_th)."""
    last = str(p[-1])
    return bool(BUYER_NAME_KEY.search(last) or (len(p) >= 2 and NAME_LEAF.match(last) and V.BUYER_KEY.search(str(p[-2]))))
BRANCH_ONLY = re.compile(r'^\(?\s*(สำนักงานใหญ่|สนักงานใหญ่|สาขา(ที่)?\s*\S*|head\s*office|branch\s*\S*)\s*\)?$', re.I)
ADDRESS_START = re.compile(r'^\s*(เลขที่|บ้านเลขที่|ที่อยู่|\d)')
PARTY_NAME = re.compile(r'^\s*(บริษัท|บจก|บมจ|ห้างหุ้นส่วน|หจก|ร้าน|คุณ|นาย|นาง|น\.ส|มูลนิธิ|สมาคม|โรงเรียน|โรงพยาบาล|สหกรณ์|กลุ่ม'
                        r'|mr\.?|mrs\.?|ms\.?|[A-Z0-9&.,\' -]{3,}\b(co|company|ltd|limited|inc|corp|corporation)\b)', re.I)
ADDRESS_LABEL = re.compile(r'\s*(ที่อยู|address)', re.I)
NAME_LABEL = re.compile(r'นามผ|ชื่อลูกค้า|ชื่อผู้ซื้อ|ลูกค้า|ได้รับเงินจาก|sold\s*to|bill\s*to|customer|buyer', re.I)
COMPANY = re.compile(r'บริษัท|ห้างหุ้นส่วน|หจก|บจก|co\.?,?\s*ltd|limited|company', re.I)


def _sim(a, b):
    from difflib import SequenceMatcher
    a, b = V.fold(a), V.fold(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def _on_page_text(name, page):
    """Best similarity of a name to an OCR block or to the end of a block (label + name printed together)."""
    best = 0.0
    n = V.fold(name)
    for b in page.blocks:
        t = V.fold(b.text)
        best = max(best, _sim(name, b.text), _sim(n, t[-len(n):]) if len(t) > len(n) else 0.0)
    return best


def _issuer_block(page):
    """The company-name block printed in the page header (top fifth), as OCR read it."""
    top = [b for b in page.blocks if b.bbox[3] <= page.height * 0.2 and COMPANY.search(b.text)]
    return min(top, key=lambda b: b.bbox[1]) if top else None


def _near_issuer(b, page):
    """b is printed in the issuer's header block (under the header company name)."""
    ib = _issuer_block(page)
    if ib is None:
        return False
    h = ib.bbox[3] - ib.bbox[1]
    cx = lambda x: (x.bbox[0] + x.bbox[2]) / 2
    return ib.bbox[1] - h <= b.bbox[1] <= ib.bbox[3] + 12 * h and abs(cx(b) - cx(ib)) < page.width * 0.3


def _issuer_name(page):
    b = _issuer_block(page)
    return b.text if b else None


def _name_crop(page, label):
    h = label.bbox[3] - label.bbox[1]
    return (max(0, label.bbox[0] - h), max(0, label.bbox[1] - 1.8 * h), page.width * 0.62, min(page.height, label.bbox[3] + 0.9 * h))


def fix_buyer_name(rec, page, rows, changes, read):
    """A buyer name that is a branch word, an address, the issuer's own name or not printed on the page is
    re-read from a crop of the customer-name line (forms often print the name small, over its label, above
    a larger «สำนักงานใหญ่»). The reading is accepted when it looks like a party name, is not the issuer
    and OCR shows it on the page."""
    if read is None:
        return
    issuer = _issuer_name(page)
    for p, v in list(V.header_paths(rec)):
        if not _is_buyer_name(p) or not isinstance(v, str) or not v.strip():
            continue
        issuers = _issuer_names(page) or ([issuer] if issuer else [])
        clear = bool(BRANCH_ONLY.match(v.strip()) or ADDRESS_START.match(v) or any(_same_party(v, x) for x in issuers))
        old_sim = _on_page_text(v, page)
        if not clear and old_sim >= 0.6:
            continue
        labels = [b for b in page.blocks if NAME_LABEL.search(b.text) and b.bbox[0] < page.width * 0.6 and b.bbox[1] > page.height * 0.1]
        # OCR may miss the small name line with its label: the address label sits right below it.
        labels = labels or [b for b in page.blocks if ADDRESS_LABEL.match(b.text) and b.bbox[0] < page.width * 0.6 and b.bbox[1] > page.height * 0.1]
        box = _customer_box(page)
        if not labels and box is None:
            if clear:
                _clear_name(rec, p, v, changes)
            return
        label = min(labels, key=lambda b: b.bbox[1]) if labels else None
        from .v2_output_shape import object_shape
        r = read(None, 'ชื่อลูกค้า/ผู้ซื้อ (บริษัทหรือบุคคล) ที่พิมพ์ต่อจากป้าย «นามผู้ซื้อ» / SOLD TO / ชื่อลูกค้า ซึ่งอาจพิมพ์ตัวเล็กทับป้าย '
                          'ไม่ใช่คำว่า สำนักงานใหญ่ ไม่ใช่ที่อยู่ และไม่ใช่ชื่อบริษัทผู้ออกเอกสาร',
                 bbox=_name_crop(page, label) if label is not None else (box[0], box[1], box[2], box[1] + (box[3] - box[1]) * 0.4),
                 schema=object_shape({'name': {'anyOf': [{'type': 'string'}, {'type': 'null'}]}}))
        new = (r or {}).get('name') if isinstance(r, dict) else None
        if not isinstance(new, str):
            if clear:
                _clear_name(rec, p, v, changes)
            return
        new = re.sub(r'^\s*(นามผู้ซื้อ|ชื่อลูกค้า|ลูกค้า|sold\s*to)\s*[:：]?\s*', '', re.sub(r'\s+', ' ', new), flags=re.I).strip()
        if (PARTY_NAME.match(new) and not BRANCH_ONLY.match(new) and not ADDRESS_START.match(new)
                and not any(_same_party(new, x) for x in issuers) and new != v
                # The old value is certainly wrong (a branch word, an address, the issuer): a party name read from
                # the name line replaces it. Otherwise the new reading must match the page better than the old one.
                and (clear or _on_page_text(new, page) >= max(0.4, old_sim + 0.1))):
            V.put(rec, p, new)
            changes.append(note(V.path_str(p), v, new, 'buyer_name_crop_reread', 'vlm_candidate+rule'))
        elif clear:
            _clear_name(rec, p, v, changes)


ISSUER_LIKE = re.compile(r'บ.?ิ?ษ.?ั?ท|จำกัด|ห้างหุ้นส่วน|co\.?,?\s*ltd|limited|company', re.I)


def _issuer_names(page):
    """Every company-name line in the page header (top fifth, outside the customer box), OCR spelling noise allowed."""
    box = _customer_box(page)
    return [b.text for b in page.blocks if b.bbox[3] <= page.height * 0.2 and ISSUER_LIKE.search(b.text)
            and not (box and _inside(b, box)) and not NAME_LABEL.search(b.text)]


def _core(name):
    return re.sub(r'บริษัท|บจก\.?|บมจ\.?|จำกัด|\(?มหาชน\)?|สำนักงานใหญ่|ห้างหุ้นส่วน(จำกัด|สามัญ)?|หจก\.?|co\.?,?\s*ltd\.?|\s|[.,()]', '', name or '', flags=re.I)


def _same_party(a, b):
    """Two readings of one company name (spelling noise allowed): the issuer's name in the buyer field."""
    ca, cb = _core(a), _core(b)
    return bool(ca and cb) and (_sim(a, b) >= 0.8 or _sim(ca, cb) >= 0.72)


def _clear_name(rec, p, v, changes):
    """A buyer name that is certainly wrong (the issuer's name, an address, a branch word) and could not be re-read
    is left empty, as the task asks for unreadable fields."""
    V.put(rec, p, None)
    changes.append(note(V.path_str(p), v, None, 'buyer_name_not_a_customer_name_cleared', 'ocr+rule'))


MASTER_CODE = re.compile(r'รหัส\S{0,12}\s*=\s*(ใช้)?\s*เลขประจำตัวผู้เสียภาษี|code\s*=\s*(the\s*)?(13-digit\s*)?tax\s*id', re.I)
VENDOR_TASK = re.compile(r'เจ้าหนี้|\bvendors?\b|\bsuppliers?\b|\bcreditors?\b', re.I)


def _master(rec):
    """(path, node, keys) of a party master record: code, name and taxpayer-id fields, no document number."""
    for p, node in [((), rec)] + [((k,), v) for k, v in rec.items() if isinstance(v, dict)]:
        keys = {n: next((k for k in node if isinstance(k, str) and re.fullmatch(rx, k, re.I)), None)
                for n, rx in (('code', r'code'), ('name', r'name_?1?|name_?th'), ('tax', r'tax_?no|tax_?id'), ('addr', r'address'), ('tel', r'telephone|tel|phone'))}
        if keys['code'] and keys['tax'] and keys['name'] and not any(V.DOCNO_KEY.search(str(k)) for k in node):
            return p, node, keys
    return None


def _single_record(rec):
    """(path, item) of the only record in a one-item records list (rec.records or rec.<obj>.records)."""
    found = []
    for p, node in [((), rec)] + [((k,), v) for k, v in rec.items() if isinstance(v, dict)]:
        for k, v in node.items():
            if isinstance(v, list):
                found.append((p + (k,), v))
    if len(found) == 1 and len(found[0][1]) == 1 and isinstance(found[0][1][0], dict):
        return found[0][0] + (0,), found[0][1][0]
    return None


def fix_master_record(rec, page, rows, changes, read, task='', own_ids=()):
    if isinstance(rec, dict) and not _master(rec):
        one = _single_record(rec)
        if one:  # a records list with one vendor: the same rules on that record
            base, item = one
            sub = []
            fix_master_record(item, page, rows, sub, read, task, own_ids)
            for c in sub:
                c['field'] = V.path_str(base) + '.' + c['field'] if c.get('field') else V.path_str(base)
            changes.extend(sub)
            return
    _fix_master_record(rec, page, rows, changes, read, task, own_ids)


def _fix_master_record(rec, page, rows, changes, read, task='', own_ids=()):
    """Vendor/customer master records (e.g. 1.1.1 รายละเอียดเจ้าหนี้).
    * When the task defines the code as the 13-digit tax id, a code that is not a valid tax id takes the
      record's valid tax id (and an empty tax id takes a valid code).
    * When the task asks for the vendor and the name read is the one printed in the customer box, the
      issuer's name, address and phone are re-read from the page header."""
    m = _master(rec) if isinstance(rec, dict) else None
    if not m:
        return
    path, node, k = m
    pre = lambda key: path + (key,)
    vendor = bool(VENDOR_TASK.search(task or '')) and 'ลูกหนี้' not in (task or '')
    labels = [b for b in page.blocks if NAME_LABEL.search(b.text)]

    def in_customer_box(b):
        return any(-0.6 * (l.bbox[3] - l.bbox[1]) <= b.bbox[1] - l.bbox[1] <= 6 * (l.bbox[3] - l.bbox[1])
                   and abs(b.bbox[0] - l.bbox[0]) < page.width * 0.35 for l in labels)
    if vendor:
        # The vendor's id is not the one printed in the customer box (that is our own id on a purchase).
        ids = [(d, b, side) for d, b, side in ocr_tax_ids(page, rows) if side != 'repaired']
        cust = {d for d, b, side in ids if side == 'buyer' or in_customer_box(b)}
        others = sorted({d for d, _, _ in ids} - cust)
        cur = V.tax_id_digits(node[k['tax']])
        seen = {d for d, _, _ in ids}
        # cur printed in the customer box, or not seen by OCR at all while one id is printed outside the box
        # in the page header: that one is the vendor's.
        header = [d for d, b, _ in ids if d in others and b.bbox[1] < page.height * 0.35]
        if cur and labels and ((cur in cust and len(others) == 1) or (cur not in seen and len(others) == 1 and header)):
            for f in ('tax', 'code'):
                if V.tax_id_digits(node[k[f]]) == cur:
                    changes.append(note(V.path_str(pre(k[f])), node[k[f]], others[0], 'vendor_tax_id_not_customer_box_id', 'ocr+rule'))
                    node[k[f]] = others[0]
    if MASTER_CODE.search(task or ''):
        code, tax = V.tax_id_digits(node[k['code']]), V.tax_id_digits(node[k['tax']])
        if tax and not code and node[k['code']] != tax:
            changes.append(note(V.path_str(pre(k['code'])), node[k['code']], tax, 'master_code_is_tax_id', 'rule')); node[k['code']] = tax
        elif code and not node[k['tax']]:
            changes.append(note(V.path_str(pre(k['tax'])), node[k['tax']], code, 'master_tax_id_from_code', 'rule')); node[k['tax']] = code
    if vendor and labels:
        _vendor_name(node, k, pre, page, changes, read, labels, in_customer_box)
        _vendor_id_by_name(node, k, pre, page, rows, changes, avoid=cust | set(own_ids or ()))
        _vendor_id_reread(node, k, pre, page, rows, changes, read, in_customer_box)
    if vendor and os.getenv('V2_VENDOR_SCAN', '1') != '0':
        from . import v2_vendor
        v2_vendor.fix(node, k, pre, page, rows, changes, read, task, own_ids)


def _vendor_id_reread(node, k, pre, page, rows, changes, read, in_customer_box):
    """The vendor's tax id when the one read is printed in the customer box or not on the page at all (small
    header print OCR missed): re-read the header beside the issuer's name; accept a check-digit-valid id that
    differs from the customer-box id."""
    if read is None:
        return
    cur = V.tax_id_digits(node[k['tax']])
    ids = [(d, b) for d, b, side in ocr_tax_ids(page, rows) if side != 'repaired']
    where = [b for d, b in ids if d == cur]
    if _issuer_block(page) is not None:
        if cur and any(_near_issuer(b, page) for b in where):
            return  # printed in the issuer's header: already the vendor's
    elif cur and where and not all(in_customer_box(b) for b in where):
        return  # printed outside the customer box: already the vendor's
    cust = {d for d, b in ids if in_customer_box(b)} | ({cur} if cur else set())
    ib = _issuer_block(page)
    if ib is not None:
        h = ib.bbox[3] - ib.bbox[1]
        bbox = (max(0, ib.bbox[0] - 2 * h), max(0, ib.bbox[1] - h), page.width, min(page.height, ib.bbox[3] + 10 * h))
    else:
        bbox = (page.width * 0.4, 0, page.width, page.height * 0.3)
    got = read(None, 'เลขประจำตัวผู้เสียภาษีอากร 13 หลักของบริษัทผู้ออกเอกสาร (พิมพ์ใต้ชื่อและที่อยู่ของผู้ออกเอกสาร) ไม่ใช่เลขของลูกค้า', bbox=bbox) or []
    for c in got:
        d = re.sub(r'\D', '', c)
        if V.valid_tax_id(d) and d not in cust:
            for f in ('tax', 'code'):
                if node[k[f]] is None or V.tax_id_digits(node[k[f]]) == cur or not V.tax_id_digits(node[k[f]]):
                    changes.append(note(V.path_str(pre(k[f])), node[k[f]], d, 'vendor_tax_id_header_reread', 'vlm_candidate+rule'))
                    node[k[f]] = d
            return


def _vendor_id_by_name(node, k, pre, page, rows, changes, avoid=()):
    """With two or more ids on the page, the vendor's is the one printed nearest below the vendor's name."""
    name = node[k['name']]
    if not isinstance(name, str):
        return
    nb = [b for b in page.blocks if _sim(name, b.text) >= 0.6 and b.bbox[1] < page.height * 0.35]
    ids = [(d, b) for d, b, side in ocr_tax_ids(page, rows) if side != 'repaired']
    issuer = _issuer_block(page)
    if not nb and issuer is not None:
        nb = [issuer]  # the vendor is the issuer: its id is printed with the header company name
    if not nb or len({d for d, _ in ids}) < 2:
        return
    n = min(nb, key=lambda b: b.bbox[1])
    h = max(1.0, n.bbox[3] - n.bbox[1])
    def dist(b):
        dy = b.bbox[1] - n.bbox[1]
        return float('inf') if dy < -h or dy > 12 * h else abs(dy) + abs(b.bbox[0] - n.bbox[0]) * 0.5
    ranked = sorted(((dist(b), d) for d, b in ids), key=lambda x: x[0])
    if ranked[0][0] == float('inf') or (len(ranked) > 1 and ranked[1][1] != ranked[0][1] and ranked[1][0] < 2 * ranked[0][0]):
        return
    best = ranked[0][1]
    cur = V.tax_id_digits(node[k['tax']])
    if best in avoid and cur not in avoid:  # the name is the buyer's: its id is not the vendor's
        return
    if cur and cur != best and cur in {d for d, _ in ids}:
        for f in ('tax', 'code'):
            if V.tax_id_digits(node[k[f]]) == cur:
                changes.append(note(V.path_str(pre(k[f])), node[k[f]], best, 'vendor_tax_id_nearest_vendor_name', 'ocr+rule'))
                node[k[f]] = best


def _vendor_name(node, k, pre, page, changes, read, labels, in_customer_box):
    name = node[k['name']]
    if read is None or not isinstance(name, str) or not name.strip():
        return
    hits = [b for b in page.blocks if _sim(name, b.text) >= 0.75 or (len(V.fold(b.text)) > len(V.fold(name)) and _sim(name, V.fold(b.text)[-len(V.fold(name)):]) >= 0.8)]
    # Re-read when the name is printed only in the customer box, or is not printed at all (a logo, a misread).
    ib = _issuer_block(page)
    issuer_ok = ib is None or _sim(name, ib.text) >= 0.6 or any(_near_issuer(b, page) for b in hits)
    if hits and not all(in_customer_box(b) for b in hits) and PARTY_NAME.match(name) and issuer_ok:
        return
    from .v2_output_shape import object_shape
    s = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    r = read(None, 'ข้อมูลผู้ออกเอกสาร (ผู้ขาย/ผู้ให้บริการ) บนหัวกระดาษ: name คือชื่อบริษัทผู้ออกเอกสาร (ภาษาไทยถ้ามี) address คือที่อยู่ของผู้ออกเอกสาร '
                   'telephone คือเบอร์โทรของผู้ออกเอกสาร ไม่ใช่ข้อมูลลูกค้า',
             bbox=(0, 0, page.width, page.height * 0.25), schema=object_shape({'name': s, 'address': s, 'telephone': s}))
    if not isinstance(r, dict) or not isinstance(r.get('name'), str):
        return
    new = re.sub(r'\s+', ' ', r['name']).strip()
    if not PARTY_NAME.match(new) or _sim(new, name) >= 0.8 or (_on_page_text(new, page) < 0.6 and not (ib and _sim(new, ib.text) >= 0.5)):
        return
    if any(in_customer_box(b) for b in page.blocks if _sim(new, b.text) >= 0.75):
        return
    changes.append(note(V.path_str(pre(k['name'])), name, new, 'vendor_name_from_header_not_customer_box', 'vlm_candidate+rule')); node[k['name']] = new
    for f in ('addr', 'tel'):
        val = r.get('address' if f == 'addr' else 'telephone')
        if k[f] and isinstance(val, str) and val.strip() and val.strip() != node[k[f]]:
            changes.append(note(V.path_str(pre(k[f])), node[k[f]], val.strip(), 'vendor_' + ('address' if f == 'addr' else 'telephone') + '_from_header', 'vlm_candidate+rule'))
            node[k[f]] = val.strip()


BOOK_LABEL = re.compile(r'เล่ม\s*ที่|เลม\s*ที่|เล่มที|book\s*no', re.I)


def add_book_number(rec, page, rows, changes, task='', read=None):
    """When the task asks for «เล่มที่/เลขที่» and the document number came back without the book part, the
    book number is the short value OCR shows after the «เล่มที่» label in the page header."""
    if 'เล่มที่' not in (task or ''):
        return
    book = None
    for lab in sorted((b for b in page.blocks if BOOK_LABEL.search(b.text) and b.bbox[1] < page.height * 0.35), key=lambda b: b.bbox[1]):
        m = BOOK_LABEL.search(lab.text)
        t = re.match(r'\s*[:.]?\s*([0-9A-Za-z\-]{1,6})\b', lab.text[m.end():])
        if t and re.search(r'\d', t.group(1)):
            book = t.group(1); break
        # The value is often printed on the dotted line, a little above or below the label, to its right.
        h = lab.bbox[3] - lab.bbox[1]; cy = (lab.bbox[1] + lab.bbox[3]) / 2
        right = [b for b in page.blocks if b is not lab and b.bbox[0] >= lab.bbox[2] - h and b.bbox[0] - lab.bbox[2] < page.width * 0.3
                 and abs((b.bbox[1] + b.bbox[3]) / 2 - cy) <= 1.2 * h and re.fullmatch(r'\s*[0-9A-Za-z\-]{1,6}\s*', b.text) and re.search(r'\d', b.text)]
        if right:
            book = min(right, key=lambda b: b.bbox[0]).text.strip(); break
    for h in [()] + [(k,) for k, v in rec.items() if isinstance(v, dict)]:
        node = V.get(rec, h) if h else rec
        dk = next((k for k in node if isinstance(k, str) and V.DOCNO_KEY.search(k) and isinstance(node[k], str)), None)
        if not dk:
            continue
        cur = node[dk].strip()
        if not book and read is not None and cur and '/' not in cur and _on_page(cur, page) and not V.tax_id_digits(cur):
            # OCR missed the label: ask the VLM for both parts and keep the book only when the number matches.
            from .v2_output_shape import object_shape
            sub = object_shape({'book_no': {'anyOf': [{'type': 'string'}, {'type': 'null'}]}, 'number': {'anyOf': [{'type': 'string'}, {'type': 'null'}]}})
            r = read(None, 'เลขที่ของเอกสารนี้ในหัวกระดาษ: book_no คือค่าหลังป้าย «เล่มที่» (ถ้าไม่มีให้ null) number คือค่าหลังป้าย «เลขที่» / No.',
                     bbox=(page.width * 0.45, 0, page.width, page.height * 0.32), schema=sub)
            if isinstance(r, dict) and isinstance(r.get('number'), str) and V.compact_id(r['number']) == V.compact_id(cur) \
                    and isinstance(r.get('book_no'), str) and re.fullmatch(r'[0-9A-Za-z\-]{1,6}', r['book_no'].strip()) \
                    and re.search(r'\d', r['book_no']) and _on_page(r['book_no'].strip(), page):
                book = r['book_no'].strip()
        if not book:
            continue
        if not cur or '/' in cur or cur == book or not _on_page(cur, page) or V.tax_id_digits(cur):
            continue
        new = f'{book}/{cur}'
        node[dk] = new; changes.append(note(V.path_str(h + (dk,)), cur, new, 'book_number_added_from_ocr', 'ocr+rule'))
        for k in [k for k in node if isinstance(k, str) and TAXNO_KEY.search(k)]:
            if node[k] in (cur, None, ''):
                changes.append(note(V.path_str(h + (k,)), node[k], new, 'tax_invoice_number_follows_document_number', 'ocr+rule')); node[k] = new


# OCR often reads แถม as แอม/แณม/แฉม; two such words side by side are the price and amount cells of a free row.
FREE = re.compile(r'แถม|free\s*of\s*charge|\bfoc\b|(?:แ[ถอณฉภ]ม\S{0,1}\s+){1}แ[ถอณฉภ]ม', re.I)
ITEM_CODE = re.compile(r'\b[A-Z]{2}\s?\d{3,}(?:-\d+)?\b')
ITEM_SUM_KEY = re.compile(r'^(sum_of_item_amount|sum_of_items?|items?_total|subtotal|total_amount)$', re.I)


def fix_free_rows(rec, page, rows, changes):
    """Rows printed as free («แถม») with an amount the VLM took from a neighbouring row: when OCR shows «แถม» on
    the row carrying the item's code and zeroing those rows makes the items add up to the printed item sum,
    their price and amounts are 0."""
    head = next((n for _, n in [((), rec)] + [((k,), v) for k, v in rec.items() if isinstance(v, dict)]
                 if any(isinstance(k, str) and ITEM_SUM_KEY.search(k) for k in n)), None)
    if head is None:
        return
    total = _amount(head[next(k for k in head if isinstance(k, str) and ITEM_SUM_KEY.search(k))])
    if total is None:
        return
    texts = [' '.join(b.text for b in r.blocks) for r in rows]
    for lk, lines in rec.items():
        if not (isinstance(lines, list) and lines and all(isinstance(x, dict) for x in lines)):
            continue
        akey = next((k for k in lines[0] if re.fullmatch(r'amount|line_?total', k, re.I)), None)
        if not akey:
            continue
        amounts = [_amount(x.get(akey)) or Decimal(0) for x in lines]
        if abs(sum(amounts) - total) <= Decimal('0.011'):
            continue
        free = []
        for i, x in enumerate(lines):
            codes = {c for v in x.values() if isinstance(v, str) for c in ITEM_CODE.findall(v)}
            if amounts[i] and codes and any(FREE.search(t) and any(re.sub(r'[\s-]', '', c) in re.sub(r'[\s-]', '', t) for c in codes) for t in texts):
                free.append(i)
        if free and abs(sum(a for i, a in enumerate(amounts) if i not in free) - total) <= Decimal('0.011'):
            for i in free:
                for k in list(lines[i]):
                    if re.search(r'price|amount', k, re.I) and _amount(lines[i][k]) not in (None, Decimal(0)):
                        new = _like(lines[i][k], Decimal(0), False)
                        changes.append(note(f'{lk}[{i}].{k}', lines[i][k], new, 'free_row_amount_zero', 'ocr+rule'))
                        lines[i][k] = new


TASK_PATTERN = re.compile(r'(?<![A-Za-z0-9])([A-Z]{1,5}[0-9]{0,6})([xX#]{2,8})(?![A-Za-z0-9])')


def task_number_patterns(task):
    """Document-number shapes the task spells out, e.g. «เลขที่รูปแบบ IVB471xxxx» -> IVB471 + 4 digits."""
    return [(pre, re.compile(re.escape(pre) + r'\d{%d}' % len(xs))) for pre, xs in TASK_PATTERN.findall(task or '') if re.search(r'[A-Z]{2}', pre)]


def fix_number_pattern(rec, page, changes, read, task=''):
    """A document number that breaks the task's own number shape (IVB47110025 for IVB471xxxx: one digit too many)
    takes the one OCR token on the page that fits the shape and differs by one digit; else a crop re-read of the
    number next to its label, accepted only when it fits the shape and differs by one digit. Matching tax-invoice
    numbers follow."""
    pats = task_number_patterns(task)
    if not pats:
        return
    fits = lambda x: any(q.fullmatch(x) for _, q in pats)
    for p, v in list(V.header_paths(rec)):
        if not V.DOCNO_KEY.search(str(p[-1])) or not isinstance(v, str) or not v.strip():
            continue
        cur = V.compact_id(v)
        if fits(cur) or not any(cur.startswith(pre[:3]) for pre, _ in pats):
            continue
        close = lambda t: fits(t) and V.digits_close(t, cur, 1)
        hits = {V.compact_id(t) for t, _ in _tokens(page) if close(V.compact_id(t))}
        reason = 'document_number_task_pattern_ocr'
        if len(hits) != 1 and read:
            label = next((b for b in page.blocks if re.fullmatch(r'\s*(เลขที่|เลขที|No\.?)\s*[:：]?\s*', b.text, re.I)
                          and b.bbox[1] < page.height * 0.4), None)
            if label is not None:
                h = label.bbox[3] - label.bbox[1]
                bbox = (label.bbox[0], label.bbox[1] - h, min(page.width, label.bbox[2] + 8 * h), label.bbox[3] + 1.5 * h)
                got = read(None, 'เลขที่เอกสารหลังป้าย «เลขที่» ในภาพนี้ ตัวอักษรและตัวเลขทุกหลักตามที่พิมพ์', bbox=bbox) or []
                hits = {V.compact_id(t) for c in got if isinstance(c, str) for t in re.findall(r'[A-Z0-9]{4,}', c.upper()) if close(V.compact_id(t))}
                reason = 'document_number_task_pattern_crop'
        if len(hits) != 1:
            continue
        new = hits.pop()
        V.put(rec, p, new)
        changes.append(note(V.path_str(p), v, new, reason, 'ocr+rule' if reason.endswith('ocr') else 'vlm_candidate+rule'))
        holder = p[:-1]
        node = V.get(rec, holder) if holder else rec
        for k in [k for k in node if isinstance(k, str) and TAXNO_KEY.search(k)]:
            if isinstance(node[k], str) and V.compact_id(node[k]) == cur:
                node[k] = new
                changes.append(note(V.path_str(holder + (k,)), v, new, 'tax_invoice_number_follows_document_number', 'rule'))


DOC_DATE_KEY = re.compile(r'^(doc|document|invoice|tax)_?date$', re.I)


def _year_ce(y):
    y = int(y)
    return y - 543 if y > 2400 else y


def fix_odd_year(rec, page, rows, changes, read):
    """A document date whose year is more than a year from today (08/10/2589 -> 2046) is re-checked: a date with the
    same day and month and a plausible year printed on the page (OCR), else read from a crop next to the «วันที่»
    label, replaces it in the same era and separator style. Nothing else proves a year, so it is never guessed."""
    import datetime
    now = datetime.date.today().year
    ok = lambda y: abs(_year_ce(y) - now) <= 1
    for p, v in list(V.header_paths(rec)):
        if not DOC_DATE_KEY.search(str(p[-1])) or not isinstance(v, str):
            continue
        m = V.DATE.fullmatch(v.strip())
        if not m or len(m.group(3)) != 4 or ok(m.group(3)):
            continue
        d, mo = int(m.group(1)), int(m.group(2))
        def pick(texts):
            ys = {x.group(3) for t in texts for x in V.DATE.finditer(t)
                  if int(x.group(1)) == d and int(x.group(2)) == mo and len(x.group(3)) == 4 and ok(x.group(3))}
            return ys.pop() if len(ys) == 1 else None
        y = pick(b.text for b in page.blocks)
        reason = 'document_date_year_from_ocr'
        if y is None and read:
            label = next((b for b in page.blocks if re.fullmatch(r'\s*(วันที่|วันที|Date)\s*[:：.]?\s*', b.text, re.I)
                          and b.bbox[1] < page.height * 0.4), None)
            if label is not None:
                h = label.bbox[3] - label.bbox[1]
                bbox = (label.bbox[0], label.bbox[1] - h, min(page.width, label.bbox[2] + 8 * h), label.bbox[3] + 1.5 * h)
                y = pick(c for c in (read(None, 'วันที่หลังป้าย «วันที่» ในภาพนี้ เป็น วว/ดด/ปปปป ตามที่พิมพ์', bbox=bbox) or []) if isinstance(c, str))
                reason = 'document_date_year_from_crop'
        if y is None:
            continue
        y = str(_year_ce(y) + 543 if int(m.group(3)) > 2400 else _year_ce(y))
        new = v.strip()[:m.start(3)] + y + v.strip()[m.end(3):]
        V.put(rec, p, new)
        changes.append(note(V.path_str(p), v, new, reason, 'ocr+rule' if reason.endswith('ocr') else 'vlm_candidate+rule'))
        holder = p[:-1]
        node = V.get(rec, holder) if holder else rec
        for k in [k for k in node if isinstance(k, str) and k != p[-1] and re.search(r'date', k, re.I)]:
            if node[k] == v:  # the same misread copied into other dates (due date, tax date)
                node[k] = new
                changes.append(note(V.path_str(holder + (k,)), v, new, reason, 'ocr+rule' if reason.endswith('ocr') else 'vlm_candidate+rule'))


def fix_tax_id_copied_from_task(rec, page, rows, changes, task=''):
    """A party tax ID that is not printed on the page but is written in the task (a customer list example) was
    copied from the prompt. It takes the one valid tax ID on the page that no other party uses (else it is kept)."""
    if not task:
        return
    printed = {d for d, _, _ in ocr_tax_ids(page, rows)} | {d for d, _ in digit_runs(page)}
    # tax_no next to a doc_no is the tax-invoice number (the VLM sometimes puts the printed id there): not a party id
    paths = [(p, v) for p, v in V.header_paths(rec) if V.TAXID_KEY.search(str(p[-1])) and not TAXNO_KEY.search(str(p[-1])) and isinstance(v, str)]
    used = {re.sub(r'\D', '', v) for _, v in paths}
    for p, v in paths:
        d = re.sub(r'\D', '', v)
        if len(d) != 13 or d in printed or d not in re.sub(r'[^\d\n ]', ' ', task).split():
            continue
        free = [x for x, _, _ in ocr_tax_ids(page, rows) if x not in used]
        if len(free) != 1:
            continue  # OCR may have missed the printed id: keep the value
        V.put(rec, p, free[0]); used.add(free[0])
        changes.append(note(V.path_str(p), v, free[0], 'tax_id_copied_from_task_replaced_by_ocr', 'ocr+rule'))


CUSTOMER_LABEL = re.compile(r'ชื่อลูกค้า|นามผู้ซื้อ|ชื่อผู้ซื้อ|^\s*NAME\s*$|SOLD\s*TO|BILL\s*TO', re.I)


def _customer_box(page):
    """(x0, y0, x1, y1) of the customer box: from its name label, the left part of the page, ~15% of the height."""
    lab = [b for b in page.blocks if CUSTOMER_LABEL.search(b.text) and b.bbox[1] < page.height * 0.45 and b.bbox[0] < page.width * 0.4]
    if not lab:
        return None
    b = min(lab, key=lambda x: x.bbox[1])
    return (max(0, b.bbox[0] - 10), max(0, b.bbox[1] - 20), page.width * 0.56, min(page.height, b.bbox[1] + page.height * 0.16))


def _inside(b, box):
    cx, cy = (b.bbox[0] + b.bbox[2]) / 2, (b.bbox[1] + b.bbox[3]) / 2
    return box[0] <= cx <= box[2] and box[1] <= cy <= box[3]


def fix_buyer_id_is_issuer(rec, page, rows, changes, read=None):
    """The buyer tax ID equals the ID printed in the issuer's corner (top of the page, outside the customer box):
    the VLM took the seller's ID. Use the valid ID OCR reads inside the customer box, else a crop re-read of that box
    (valid check digit, not the issuer's ID), else clear the buyer ID: an empty ArCode is safer than the seller's."""
    paths = _party_paths(rec)
    bp = paths.get('buyer')
    if bp is None:
        return
    cur = V.tax_id_digits(V.get(rec, bp))
    box = _customer_box(page)
    if not cur or box is None:
        return
    ids = ocr_tax_ids(page, rows)
    issuer = {d for d, b, _ in ids if not _inside(b, box) and b.bbox[1] < page.height * 0.25 and b.bbox[0] > page.width * 0.5}
    if cur not in issuer:
        return
    inside = {d for d, b, _ in ids if _inside(b, box) and d not in issuer}
    new, reason = (inside.pop(), 'buyer_tax_id_was_issuer_id_ocr_customer_box') if len(inside) == 1 else (None, None)
    if new is None and read is not None:
        got = read(None, 'เลขประจำตัวผู้เสียภาษี 13 หลักของลูกค้าในกรอบนี้ (บรรทัดท้ายของชื่อและที่อยู่ลูกค้า)', bbox=box) or []
        cands = {re.sub(r'\D', '', c) for c in got if isinstance(c, str)}
        cands = {c for c in cands if V.valid_tax_id(c) and c not in issuer}
        if len(cands) == 1:
            new, reason = cands.pop(), 'buyer_tax_id_was_issuer_id_crop_customer_box'
    old = V.get(rec, bp)
    V.put(rec, bp, new)
    changes.append(note(V.path_str(bp), old, new, reason or 'buyer_tax_id_was_issuer_id_cleared', 'ocr+rule' if reason and 'ocr' in reason else 'vlm_candidate+rule'))
    holder = bp[:-1]
    node = V.get(rec, holder) if holder else rec
    for k in [k for k in node if isinstance(k, str) and re.search(r'^(ar|customer|debtor)_?code$', k, re.I)]:
        if V.tax_id_digits(node[k]) == cur:
            node[k] = new or ''
            changes.append(note(V.path_str(holder + (k,)), cur, node[k], 'ar_code_follows_buyer_tax_id', 'rule'))


def reread_empty_buyer_id(rec, page, rows, changes, read):
    """An empty buyer tax ID while the page has a customer box: re-read the box (zoomed crop, JSON answer). Accepted
    only with a valid check digit and when it is not the issuer's ID or the seller's."""
    bp = _party_paths(rec).get('buyer')
    if bp is None or V.tax_id_digits(V.get(rec, bp)) or V.get(rec, bp) not in (None, ''):
        return
    box = _customer_box(page)
    if box is None:
        return
    others = {V.tax_id_digits(v) for p, v in V.header_paths(rec) if V.TAXID_KEY.search(str(p[-1])) and p != bp} - {None}
    others |= {d for d, b, _ in ocr_tax_ids(page, rows) if not _inside(b, box) and b.bbox[1] < page.height * 0.25}
    from .v2_output_shape import object_shape
    r = read(None, 'tax_id = เลขประจำตัวผู้เสียภาษี 13 หลักของลูกค้าในกรอบนี้ (บรรทัดท้ายของชื่อและที่อยู่ลูกค้า) ตามที่พิมพ์', bbox=box,
             schema=object_shape({'tax_id': {'anyOf': [{'type': 'string'}, {'type': 'null'}]}}))
    got = re.sub(r'\D', '', (r or {}).get('tax_id') or '') if isinstance(r, dict) else ''
    if V.valid_tax_id(got) and got not in others:
        old = V.get(rec, bp); V.put(rec, bp, got)
        changes.append(note(V.path_str(bp), old, got, 'buyer_tax_id_crop_reread_customer_box', 'vlm_candidate+rule'))


def fix_line_quantity(rec, page, changes):
    """A line whose quantity x price disagrees with its amount, while all line amounts add up to the printed sum of
    items (so the amounts are right), takes amount / price as its quantity when that is a whole number OCR shows
    on the page (7,506.00 / 18.00 = 417, printed «417»). Otherwise nothing changes: price or quantity could be the
    misread one."""
    from .v2_enforce import _line_keys, items_subtotal, _dec, CENT
    sub = items_subtotal(rec)
    if sub is None:
        return
    printed = {t.replace(',', '') for b in page.blocks for t in re.findall(r'(?<![\d.,])\d{1,3}(?:,\d{3})*(?![\d.,])', b.text)}
    for lk, lines in list(rec.items()):
        if not (isinstance(lines, list) and lines and all(isinstance(x, dict) for x in lines)):
            continue
        qk, pk, ak = _line_keys(lines)
        if not (qk and pk and ak):
            continue
        amts = [_dec(x.get(ak)) for x in lines]
        if any(a is None for a in amts) or abs(sum(amts) - sub) > CENT:
            continue
        for i, x in enumerate(lines):
            q, pr = _dec(x.get(qk)), _dec(x.get(pk))
            if q is None or not pr or abs(q * pr - amts[i]) <= CENT:
                continue
            n = amts[i] / pr
            if n != n.to_integral() or n <= 0 or str(int(n)) not in printed:
                continue
            old = x[qk]; new = str(int(n)) if isinstance(old, str) else int(n)
            x[qk] = new
            changes.append(note(f'{lk}[{i}].{qk}', old, new, 'quantity_is_amount_over_price_ocr', 'ocr+rule'))
