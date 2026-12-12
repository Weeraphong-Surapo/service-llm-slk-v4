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
    for node, tk, nk, holder in _buyer_fields(rec):
        v = node.get(nk)
        name = lookup(client, V.tax_id_digits(node.get(tk)))
        if not name or v == name:
            continue
        if isinstance(v, str) and v.strip() and (page is None or (shown(v) >= 0.6 and shown(v) >= shown(name))):
            continue
        if name:
            node[nk] = name
            changes.append(note(V.path_str(holder + (nk,)), v, name, 'buyer_name_from_customer_registry', 'registry'))
            # the address was read from the same faded box: the registry address, when the page does not show the read one
            ak = next((k for k in node if isinstance(k, str) and ADDR_KEY.search(k)), None)
            addr = _top('addresses', 'address', client, V.tax_id_digits(node.get(tk))) if ak else None
            if addr and node.get(ak) != addr and not (isinstance(node.get(ak), str) and page is not None and _on_text(node[ak], page) >= 0.85):
                changes.append(note(V.path_str(holder + (ak,)), node.get(ak), addr, 'buyer_address_from_customer_registry', 'registry'))
                node[ak] = addr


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
