"""Customer registry: buyer tax ID -> buyer name, learned per client (API key) from pages where the name was read
cleanly, and used only to fill a buyer name that is still empty (faded carbon copies print the name too faintly
to read, while the larger 13-digit tax ID stays readable).

A pair is learned only when OCR proves both halves on the same page: the tax ID is printed with a valid check
digit, and the name is printed (OCR similarity >= 0.85), looks like a party name, and is not the issuer's own
name, an address or a branch word. A name is used when it was seen at least V2_REGISTRY_MIN_SEEN times
(default 1) and holds at least two thirds of the sightings for that tax ID. Values that are present are never
changed. V2_CUSTOMER_REGISTRY=0 turns it off.
"""
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

LOG = logging.getLogger(__name__)
_lock = threading.Lock()


def _path():
    q = os.getenv('V2_QUEUE_DB')
    p = os.getenv('V2_REGISTRY_DB') or (str(Path(q).with_name('customers.sqlite')) if q else None)
    return p if os.getenv('V2_CUSTOMER_REGISTRY', '1') != '0' else None


def _db(path):
    c = sqlite3.connect(path, timeout=10)
    c.execute('CREATE TABLE IF NOT EXISTS names(client TEXT, tax_id TEXT, name TEXT, seen INTEGER, updated REAL,'
              ' PRIMARY KEY(client, tax_id, name))')
    c.execute('CREATE TABLE IF NOT EXISTS addresses(client TEXT, tax_id TEXT, address TEXT, seen INTEGER, updated REAL,'
              ' PRIMARY KEY(client, tax_id, address))')
    c.execute('CREATE TABLE IF NOT EXISTS numbers(client TEXT, issuer TEXT, number TEXT, seen INTEGER, updated REAL,'
              ' PRIMARY KEY(client, issuer, number))')
    c.execute('CREATE TABLE IF NOT EXISTS prefixes(client TEXT, issuer TEXT, prefix TEXT, seen INTEGER, updated REAL,'
              ' PRIMARY KEY(client, issuer, prefix))')
    return c


def _bump(table, client, key, value, weight=1):
    path = _path()
    if not path:
        return
    try:
        with _lock, closing(_db(path)) as c, c:
            c.execute(f'INSERT INTO {table} VALUES(?,?,?,?,?) ON CONFLICT DO UPDATE SET seen=seen+?, updated=excluded.updated',
                      (client, key, value, weight, time.time(), weight))
    except sqlite3.Error:
        LOG.warning('customer registry write failed', exc_info=True)


def _top(table, col, client, key):
    path = _path()
    if not path or not client or not key or not os.path.exists(path):
        return None
    try:
        with _lock, closing(_db(path)) as c:
            rows = c.execute(f'SELECT {col}, seen FROM {table} WHERE client=? AND {"issuer" if table == "prefixes" else "tax_id"}=? ORDER BY seen DESC',
                             (client, key)).fetchall()
    except sqlite3.Error:
        return None
    total = sum(s for _, s in rows)
    return rows[0][0] if rows and rows[0][1] * 3 >= total * 2 else None


ADDR_KEY = re.compile(r'^(buyer|customer|ar|debtor)_?(bill_?)?address$', re.I)
DOC_PREFIX = re.compile(r'^([A-Z]{2,5})-?(\d{5,})$')


def issuer_id(page, rows):
    """The issuer's tax ID: a valid ID printed in the top quarter, right half, outside the customer box."""
    from .v2_verify import ocr_tax_ids, _customer_box, _inside
    box = _customer_box(page)
    ids = [d for d, b, _ in ocr_tax_ids(page, rows) if b.bbox[1] < page.height * 0.25 and b.bbox[0] > page.width * 0.5
           and not (box and _inside(b, box))]
    return ids[0] if len(set(ids)) == 1 else None


def _norm(name):
    return re.sub(r'\s+', ' ', name).strip()


def _buyer_fields(rec):
    from . import v2_validate as V
    from .v2_verify import BUYER_NAME_KEY
    out = []
    for p, v in V.header_paths(rec):
        if V.TAXID_KEY.search(str(p[-1])) and V.BUYER_KEY.search(' '.join(map(str, p))):
            holder = p[:-1]
            node = V.get(rec, holder) if holder else rec
            nk = next((k for k in node if isinstance(k, str) and BUYER_NAME_KEY.search(k)), None)
            if nk:
                out.append((node, p[-1], nk, holder))
    return out


def learn(client, rec, page, rows, changed=()):
    """Remember the page's (buyer tax ID, buyer name/address) when OCR proves both, and the issuer's document-number
    prefix when OCR shows the number. changed: field paths filled by rules (not readings)."""
    path = _path()
    if not path or not client or not isinstance(rec, dict) or page is None:
        return
    from . import v2_validate as V
    iss = issuer_id(page, rows)
    if iss:
        toks = {V.compact_id(t) for b in page.blocks for t in re.findall(r'[A-Z0-9-]{6,}', b.text)}
        for p, v in V.header_paths(rec):
            # OCR shows the number exactly: a proven reading, whichever rule set it
            if V.DOCNO_KEY.search(str(p[-1])) and isinstance(v, str) and V.compact_id(v) in toks \
                    and (m := DOC_PREFIX.match(v.strip())):
                _bump('prefixes', client, iss, m.group(1))
                _bump('numbers', client, iss, m.group(1) + m.group(2))
    from . import v2_validate as V
    from .v2_verify import (ocr_tax_ids, _on_page_text, _issuer_names, _same_party, PARTY_NAME, BRANCH_ONLY,
                            ADDRESS_START)
    printed = {d for d, _, _ in ocr_tax_ids(page, rows)}
    issuers = _issuer_names(page)
    for node, tk, nk, holder in _buyer_fields(rec):
        tid, name = V.tax_id_digits(node.get(tk)), node.get(nk)
        if not tid or tid not in printed or not isinstance(name, str) or not name.strip():
            continue
        if V.path_str(holder + (nk,)) in changed:
            continue  # filled by a rule (registry, task list): not a reading
        ak = next((k for k in node if isinstance(k, str) and ADDR_KEY.search(k)), None)
        addr = node.get(ak) if ak else None
        if isinstance(addr, str) and len(addr) > 15 and V.path_str(holder + (ak,)) not in changed and _on_page_text(addr, page) >= 0.85:
            _bump('addresses', client, tid, _norm(addr))
        name = _norm(name)
        if (not PARTY_NAME.match(name) or BRANCH_ONLY.match(name) or ADDRESS_START.match(name)
                or any(_same_party(name, x) for x in issuers) or _on_page_text(name, page) < 0.85):
            continue
        try:
            with _lock, closing(_db(path)) as c, c:
                c.execute('INSERT INTO names VALUES(?,?,?,1,?) ON CONFLICT(client,tax_id,name) DO UPDATE SET seen=seen+1, updated=excluded.updated',
                          (client, tid, name, time.time()))
        except sqlite3.Error:
            LOG.warning('customer registry write failed', exc_info=True)


def learn_task(client, task):
    """Customers the user lists in the task as NAME (13-digit tax ID) are the user's own registry entries."""
    path = _path()
    if not path or not client or not task:
        return
    from . import v2_validate as V
    from .v2_enforce import REGISTRY
    pairs = {(tid, _norm(n)) for n, tid in REGISTRY.findall(task) if V.valid_tax_id(tid)}
    if not pairs:
        return
    try:
        with _lock, closing(_db(path)) as c, c:
            for tid, n in pairs:
                # weight 3: a user-written name outranks a few machine readings, and keeps the same score on every repeat
                c.execute('INSERT INTO names VALUES(?,?,?,3,?) ON CONFLICT(client,tax_id,name) DO UPDATE SET seen=MAX(seen,3), updated=excluded.updated',
                          (client, tid, n, time.time()))
    except sqlite3.Error:
        LOG.warning('customer registry write failed', exc_info=True)


def lookup(client, tax_id):
    path = _path()
    if not path or not client or not tax_id or not os.path.exists(path):
        return None
    try:
        with _lock, closing(_db(path)) as c:
            rows = c.execute('SELECT name, seen FROM names WHERE client=? AND tax_id=? ORDER BY seen DESC', (client, tax_id)).fetchall()
    except sqlite3.Error:
        return None
    total = sum(s for _, s in rows)
    if not rows or rows[0][1] < int(os.getenv('V2_REGISTRY_MIN_SEEN', '1')) or rows[0][1] * 3 < total * 2:
        return None
    return rows[0][0]


def fill(client, rec, changes, page=None):
    """A buyer name next to a valid buyer tax ID takes the registry name for that ID when it is empty, or when OCR
    does not show it anywhere on the page (a guess at faded print). A name the page shows is never changed."""
    if not isinstance(rec, dict):
        return
    from . import v2_validate as V
    from .v2_exceptions import note
    from .v2_verify import _core, _sim
    def shown(x):  # how well the page shows the name, company words (บริษัท/จำกัด) left out
        cx = _core(x)
        return max((_sim(cx, _core(b.text)) for b in page.blocks), default=0.0) if cx and page is not None else 0.0
    from . import v2_entrepreneur as E
    for node, tk, nk, holder in _buyer_fields(rec):
        v = node.get(nk)
        tid = V.tax_id_digits(node.get(tk))
        ak = next((k for k in node if isinstance(k, str) and ADDR_KEY.search(k)), None)
        name = lookup(client, tid)
        named = False
        if name and v != name and not (isinstance(v, str) and v.strip() and (page is None or (shown(v) >= 0.6 and shown(v) >= shown(name)))):
            node[nk] = name; named = True
            changes.append(note(V.path_str(holder + (nk,)), v, name, 'buyer_name_from_customer_registry', 'registry'))
            # the address was read from the same faded box: the registry address, when the page does not show the read one
            addr = _top('addresses', 'address', client, tid) if ak else None
            if addr and node.get(ak) != addr and not (isinstance(node.get(ak), str) and page is not None and _on_text(node[ak], page) >= 0.85):
                changes.append(note(V.path_str(holder + (ak,)), node.get(ak), addr, 'buyer_address_from_customer_registry', 'registry'))
                node[ak] = addr
        if not tid:
            continue
        # The entrepreneur API answer for this tax ID fills what is still empty or not sure. A value the page shows
        # is kept, except a 1-2 character misreading of the name, and an address that is the issuer's (printed in
        # the header), has no house number, or misreads the API address (same house number and postcode).
        v = node.get(nk)
        blank = not (isinstance(v, str) and v.strip())
        name_unsure = not named and not name and (blank or (page is not None and shown(v) < 0.6))
        av = node.get(ak) if ak else None
        aempty = not (isinstance(av, str) and av.strip())
        got = E.info(tid)
        if not got:
            if E.known_missing(tid):
                E._miss(tid, v if not blank else None, 'not_found')
            continue
        if not name_unsure and not blank and not E.same_party(v, got):
            E._miss(tid, v, 'name_mismatch', f"เจ้าของเลขภาษีคือ {got.get('name')}")
            continue  # the printed buyer is not the tax ID owner: the ID is the other party's or misread
        ename = got.get('name')
        if ename and v != ename and not named and (name_unsure or E.near_miss(v, ename)):
            node[nk] = ename
            changes.append(note(V.path_str(holder + (nk,)), v, ename, 'buyer_name_from_entrepreneur_api', 'entrepreneur_api'))
        if not ak:
            continue
        eaddr = got.get('address')
        bk = next((k for k in node if isinstance(k, str) and re.search(r'branch', k, re.I) and not re.search(r'name', k, re.I)), None)
        code = re.sub(r'\D', '', str(node.get(bk) or '')) if bk else ''
        if code and int(code) != 0:  # a buyer branch: its VAT address, else only an empty address is filled
            br = (got.get('branches') or {}).get(code.zfill(5))
            eaddr = br.get('address') if br else (eaddr if aempty else None)
        if not eaddr or av == eaddr:
            continue
        unsure = aempty or (page is not None and _on_text(av, page) < 0.85)
        wrong = not aempty and ((page is not None and _issuer_text(av, page)) or (not E.HOUSE_NO.match(av.strip()) and E.HOUSE_NO.match(eaddr)
                 and (m := E.POSTCODE.search(av)) and m.group(1) in eaddr) or E.same_place(av, eaddr))
        if unsure or wrong:
            node[ak] = eaddr
            changes.append(note(V.path_str(holder + (ak,)), av, eaddr, 'buyer_address_from_entrepreneur_api', 'entrepreneur_api'))


def _issuer_text(v, page):
    """The value is printed in the page header (top quarter, outside the customer box): the issuer's, not the buyer's."""
    from . import v2_validate as V
    from .v2_verify import _customer_box, _inside
    from .v2_verify import _sim
    box = _customer_box(page)
    key = V.fold(v)[:25]
    if len(key) < 12:
        return False
    for b in page.blocks:
        if b.bbox[3] > page.height * 0.25 or (box and _inside(b, box)):
            continue
        t = V.fold(b.text)
        i = t.find(key[:4])  # the house number and the start of the street, OCR noise allowed after it
        if i >= 0 and _sim(key, t[i:i + len(key)]) >= 0.75:
            return True
    return False


def _on_text(v, page):
    from .v2_verify import _on_page_text
    return _on_page_text(v, page)


LOOKALIKE = str.maketrans({'T': 'I', '1': 'I', 'l': 'I', '|': 'I', '0': 'O'})


def _prefix(client, issuer):
    """The issuer's prefix. OCR also misreads I as T, so look-alike variants (IVB/TVB) are one prefix; the
    invoice form (IV.., INV..) wins over its look-alike, as no Thai form numbers invoices TV..."""
    path = _path()
    if not path or not os.path.exists(path):
        return None
    try:
        with _lock, closing(_db(path)) as c:
            rows = c.execute('SELECT prefix, seen FROM prefixes WHERE client=? AND issuer=?', (client, issuer)).fetchall()
    except sqlite3.Error:
        return None
    groups = {}
    for p, n in rows:
        groups.setdefault(p.translate(LOOKALIKE), []).append((p, n))
    if not groups:
        return None
    key, members = max(groups.items(), key=lambda kv: sum(n for _, n in kv[1]))
    if sum(n for _, n in members) * 3 < sum(n for _, n in rows) * 2:
        return None
    inv = [p for p, _ in members if re.match(r'I(NV|V)', p)]
    return inv[0] if inv else max(members, key=lambda x: x[1])[0]


def fix_prefix(client, rec, page, rows, changes):
    """A document number whose letter prefix differs from the issuer's usual prefix only by look-alike glyphs
    (TVB-4710020 for IVB...) takes that prefix, without the stray dash. Digits are never changed."""
    if not client or page is None or not isinstance(rec, dict):
        return
    from . import v2_validate as V
    from .v2_exceptions import note
    iss = issuer_id(page, rows)
    pre = _prefix(client, iss) if iss else None
    if not pre:
        return
    for p, v in list(V.header_paths(rec)):
        if not (V.DOCNO_KEY.search(str(p[-1])) or re.search(r'^tax_?(no|invoice_?no)$', str(p[-1]), re.I)) or not isinstance(v, str):
            continue
        m = DOC_PREFIX.match(v.strip())
        if not m or m.group(1) == pre and '-' not in v:
            continue
        got = m.group(1)
        if len(got) == len(pre) and got != pre and all(a == b or a.translate(LOOKALIKE) == b for a, b in zip(got, pre)) or (got == pre and '-' in v):
            new = pre + m.group(2)
            V.put(rec, p, new)
            changes.append(note(V.path_str(p), v, new, 'document_number_issuer_prefix', 'registry'))


def number_shape(client, issuer):
    """(regex, lead) of the issuer's document numbers from 3+ OCR-proven ones: the usual prefix, the usual digit
    count and the leading digits all of them share (IVB471 + 4 digits). None when the history is too thin or mixed."""
    path = _path()
    if not path or not client or not issuer or not os.path.exists(path):
        return None
    try:
        with _lock, closing(_db(path)) as c:
            nums = [r[0] for r in c.execute('SELECT number FROM numbers WHERE client=? AND issuer=?', (client, issuer))]
    except sqlite3.Error:
        return None
    pre = _prefix(client, issuer)
    parts = [DOC_PREFIX.match(n) for n in nums]
    digits = [m.group(2) for m in parts if m and m.group(1).translate(LOOKALIKE) == (pre or '').translate(LOOKALIKE)]
    if not pre or len(digits) < 3:
        return None
    from collections import Counter
    n, k = Counter(len(d) for d in digits).most_common(1)[0]
    if k * 3 < len(digits) * 2:
        return None
    same = [d for d in digits if len(d) == n]
    lead = os.path.commonprefix(same)[:max(0, n - 3)]
    return re.compile(re.escape(pre + lead) + r'\d{%d}' % (n - len(lead))), pre + lead


def _enhanced(page, bbox, scale=3):
    """Grayscale, contrast-stretched, enlarged crop: faint carbon-copy print gets dark strokes."""
    import base64
    import io
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(page.image)) as im:
        r = ImageOps.autocontrast(im.convert('L').crop(tuple(int(v) for v in bbox)), cutoff=2)
        r = r.resize((r.width * scale, r.height * scale), Image.LANCZOS)
        if max(r.size) > 1800:
            r.thumbnail((1800, 1800))
        buf = io.BytesIO(); r.convert('RGB').save(buf, format='PNG')
        return base64.b64encode(buf.getvalue()).decode()


def fix_number_shape(client, rec, page, rows, changes, chat):
    """A document number that is empty, or does not fit the issuer's learned shape (IVB471 + 4 digits), is re-read
    from a zoomed crop next to its «เลขที่» label, plain and contrast-enhanced. A reading is used only when it fits
    the shape; when the old value had digits, the new one must be within one digit of it. Tax-invoice numbers
    that were empty or equal to the old value follow."""
    if not client or page is None or chat is None or not isinstance(rec, dict):
        return
    from . import v2_validate as V
    from .v2_exceptions import note
    iss = issuer_id(page, rows)
    sh = number_shape(client, iss) if iss else None
    if not sh:
        return
    pat, _ = sh
    label = next((b for b in page.blocks if re.fullmatch(r'\s*(เลขที่|เลขที|No\.?)\s*[:：.]?\s*', b.text, re.I)
                  and b.bbox[1] < page.height * 0.4 and b.bbox[0] > page.width * 0.45), None)
    if label is None:
        return
    h = label.bbox[3] - label.bbox[1]
    bbox = (label.bbox[0], max(0, label.bbox[1] - 0.6 * h), min(page.width, label.bbox[2] + 9 * h), min(page.height, label.bbox[3] + 1.2 * h))
    for p, v in list(V.header_paths(rec)):
        if not V.DOCNO_KEY.search(str(p[-1])):
            continue
        cur = V.compact_id(v) if isinstance(v, str) else ''
        if cur and pat.fullmatch(cur):
            continue
        import base64
        from .v2_ocr import crop
        got = None
        # plain, contrast-enhanced, then a tighter 4x crop of the value right of the label (faint carbon copies)
        tight = (label.bbox[2] - 0.2 * h, label.bbox[1] - 0.3 * h, min(page.width, label.bbox[2] + 6 * h), label.bbox[3] + 0.6 * h)
        for img in (base64.b64encode(crop(page, bbox, pad=0.1)).decode(), _enhanced(page, bbox), _enhanced(page, tight, 4)):
            try:
                # JSON-schema call: a free-text image call can run to the 180 s timeout on this model
                import json
                from .v2_output_shape import object_shape
                txt = chat(os.getenv('V2_STRUCTURER', 'qwen3-vl:8b-instruct'), img,
                           [{'role': 'user', 'content': 'number = เลขที่เอกสารหลังป้าย «เลขที่» / NO. ในภาพนี้ ตัวอักษรและตัวเลขทุกหลักตามที่พิมพ์'}],
                           object_shape({'number': {'anyOf': [{'type': 'string'}, {'type': 'null'}]}}), num_predict=60)
                txt = (json.loads(txt) or {}).get('number') or ''
            except Exception:
                LOG.info('number re-read failed', exc_info=True)
                continue
            cands = {x for x in re.findall(r'[A-Z0-9]{6,}', re.sub(r'[\s-]', '', (txt or '').upper()))}
            cands = {c for c in cands if pat.fullmatch(c) and (not re.search(r'\d{4}', cur) or V.digits_close(c, cur, 1))}
            if len(cands) == 1:
                got = cands.pop(); break
        if not got or got == cur:
            continue
        V.put(rec, p, got)
        changes.append(note(V.path_str(p), v, got, 'document_number_issuer_shape_crop', 'vlm_candidate+registry'))
        holder = p[:-1]
        node = V.get(rec, holder) if holder else rec
        for k in [k for k in node if isinstance(k, str) and re.search(r'^tax_?(no|invoice_?no)$', k, re.I)]:
            if isinstance(node[k], str) and node[k] and V.compact_id(node[k]) == cur:
                changes.append(note(V.path_str(holder + (k,)), node[k], got, 'tax_invoice_number_follows_document_number', 'rule'))
                node[k] = got


def own_issuers(client):
    """The tax ids the client issues its own documents under: the issuer its sales invoices are numbered for. Only a clear
    leader counts (at least 20 sightings and three times the runner-up), so a few vendor documents never pass for it."""
    path = _path()
    if not path or not client or not os.path.exists(path):
        return set()
    try:
        with _lock, closing(_db(path)) as c:
            rows = c.execute('SELECT issuer, SUM(seen) FROM numbers WHERE client=? GROUP BY issuer ORDER BY 2 DESC LIMIT 2', (client,)).fetchall()
    except sqlite3.Error:
        return set()
    if not rows or rows[0][1] < 20 or (len(rows) > 1 and rows[0][1] < 3 * rows[1][1]):
        return set()
    return {rows[0][0]}
