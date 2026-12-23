"""Entrepreneur lookup by tax ID (registered juristic persons), used when the customer registry has no answer.

GET {ENTREPRENEUR_API_URL}/{tax_id} with the X-API-Key header. Without ENTREPRENEUR_API_KEY the lookup is off.
Only IDs with a valid check digit are sent. A found record is cached for ENTREPRENEUR_CACHE_DAYS (default 30), a
404 for one day. Network errors and other statuses are not cached and give None, so OCR never fails because of it.
"""
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing

LOG = logging.getLogger(__name__)
_lock = threading.Lock()
DEFAULT_URL = 'https://seminar2515.com/api/entrepreneurs'
HAS_FORM = re.compile(r'^(บริษัท|บจก|บมจ|ห้างหุ้นส่วน|หจก|ห้างหุ้นส่วนสามัญ)')


def _path():
    from .v2_registry import _path as registry_path
    return registry_path()


def _db(path):
    c = sqlite3.connect(path, timeout=10)
    c.execute('CREATE TABLE IF NOT EXISTS entrepreneurs(tax_id TEXT PRIMARY KEY, name TEXT, address TEXT, fetched REAL)')
    return c


def full_name(data):
    """Legal name with its form word: the API gives 'พงษ์จิตต์ จำกัด' and type 'บริษัทจำกัด'."""
    name = re.sub(r'\s+', ' ', str(data.get('legal_name') or data.get('name') or '')).strip()
    kind = str(data.get('juristic_type') or '').strip()
    if not name or HAS_FORM.match(name):
        return name or None
    if kind.startswith('บริษัท'):
        return f'บริษัท {name}'
    if kind.startswith('ห้างหุ้นส่วน'):
        return f'{kind} {name}'
    return name


AREA = re.compile(r'(?:แขวง|ตำบล|ต\.)\s*(\S+)\s+(?:เขต|อำเภอ|อ\.)\s*(\S+)\s+(?:จังหวัด|จ\.)?\s*(\S+)\s*$')


def postcode(addr):
    """The postcode for the address's sub-district/district/province from the Thai address list, when it is one."""
    m = AREA.search(addr or '')
    if not m:
        return None
    from .v2_thai import address_rows
    sub, dist, prov = m.groups()
    prov = 'กรุงเทพมหานคร' if prov.startswith('กรุงเทพ') else prov
    codes = {r[3] for r in address_rows() if r[0] == sub and r[1] == dist and r[2] == prov}
    return codes.pop() if len(codes) == 1 else None


def clean_address(a):
    a = re.sub(r'\s+', ' ', str(a or '')).strip().replace('เขตเขต', 'เขต')  # the source repeats 'เขต' for some districts
    if a and not re.search(r'\b\d{5}$', a):  # the API leaves the postcode out
        try:
            if code := postcode(a):
                a = f'{a} {code}'
        except Exception:
            LOG.warning('postcode lookup failed', exc_info=True)
    return a or None


def _cached(c, tax_id):
    row = c.execute('SELECT name, address, fetched FROM entrepreneurs WHERE tax_id=?', (tax_id,)).fetchone()
    if not row:
        return None
    name, addr, at = row
    ttl = float(os.getenv('ENTREPRENEUR_CACHE_DAYS', '30')) if name else 1.0
    return (name, clean_address(addr) if addr else addr) if time.time() - at < ttl * 86400 else None


def _fetch(tax_id):
    """(name, address) from the API; (None, None) when it has no such ID; raises on any other failure."""
    key = os.getenv('ENTREPRENEUR_API_KEY')
    url = (os.getenv('ENTREPRENEUR_API_URL') or DEFAULT_URL).rstrip('/') + '/' + tax_id
    req = urllib.request.Request(url, headers={'accept': 'application/json', 'X-API-Key': key})
    try:
        with urllib.request.urlopen(req, timeout=float(os.getenv('ENTREPRENEUR_TIMEOUT', '5'))) as r:
            data = json.load(r).get('data') or {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        raise
    return full_name(data), clean_address(data.get('address'))


def lookup(tax_id):
    """(name, address) for a valid tax ID, or None when unknown or the API is off or unreachable."""
    if not tax_id or not os.getenv('ENTREPRENEUR_API_KEY') or not re.fullmatch(r'\d{13}', tax_id):
        return None
    path = _path()
    if path and os.path.exists(path):
        try:
            with _lock, closing(_db(path)) as c:
                hit = _cached(c, tax_id)
            if hit is not None:
                return hit if hit[0] else None
        except sqlite3.Error:
            pass
    try:
        name, addr = _fetch(tax_id)
    except Exception as e:  # network, timeout, bad JSON, 401/5xx: skip this time, try again on the next page
        LOG.warning('entrepreneur lookup failed for %s: %s', tax_id[:4] + '*' * 9, e.__class__.__name__)
        return None
    if path:
        try:
            with _lock, closing(_db(path)) as c, c:
                c.execute('INSERT OR REPLACE INTO entrepreneurs VALUES(?,?,?,?)', (tax_id, name, addr, time.time()))
        except sqlite3.Error:
            LOG.warning('entrepreneur cache write failed', exc_info=True)
    return (name, addr) if name else None


BRANCH_TAIL = re.compile(r'\s*\(?\s*(สำนักงานใหญ่|สาขา|head\s*office\b|branch\b).*$', re.I)
HQ = re.compile(r'สำนักงานใหญ่|head\s*office|^0{5}$', re.I)


def _branch(name, tax):
    """The branch part the document prints (name tail or /00005 after the tax ID), and whether it is a sub-branch."""
    m = BRANCH_TAIL.search(name or '') if isinstance(name, str) else None
    tail = m.group(0).strip() if m else ''
    code = tax.split('/', 1)[1].strip() if isinstance(tax, str) and '/' in tax else ''
    sub = bool(tail and not HQ.search(tail)) or bool(code and not HQ.match(code))
    return tail, sub


PARTY_ADDR = re.compile(r'(bill_?|billing_?|tax_?)?address_?1?', re.I)


def _party_shape(schema):
    """(path, keys, is_list) for party records the schema asks for: an array of records (registers), or one flat
    object holding a name and a tax ID (a single party per document)."""
    from . import v2_register as G
    if not isinstance(schema, dict):
        return None
    def with_addr(keys, props):  # debtor schemas (2.1.1) name it BillAddress
        if not keys['addr']:
            keys = {**keys, 'addr': next((k for k in props if PARTY_ADDR.fullmatch(k)), None)}
        return keys
    found = G.record_list_path(schema)
    if found:
        def items(node, path):
            for k in path:
                node = (node.get('properties') or {}).get(k) or {}
            return (node.get('items') or {}).get('properties') or {}
        return found[0], with_addr(found[2], items(schema, found[0])), True
    def walk(node, path):
        if not isinstance(node, dict):
            return None
        props = node.get('properties') or {}
        keys = {n: next((k for k in props if re.fullmatch(rx, k, re.I)), None) for n, rx in G.KEYS}
        if path and keys['name'] and keys['tax']:
            return path, with_addr(keys, props), False
        for k, v in props.items():
            if (r := walk(v, path + (k,))):
                return r
        return None
    return walk(schema, ())


def _field(base, i, k):
    return f'{base[:-1]}.{k}' if base.endswith('#') else f'{base}[{i}].{k}'


def _sure_name(v, page):
    from .v2_verify import _on_page_text
    return page is not None and _on_page_text(v, page) >= 0.85


def _sure_address(v, page):
    """Most of the address words are printed on the page (an address often spans several OCR lines)."""
    if page is None:
        return False
    from . import v2_validate as V
    text = V.fold(' '.join(b.text for b in page.blocks)).replace(' ', '')
    words = [V.fold(w) for w in v.split() if len(w) > 1]
    return bool(words) and sum(1 for w in words if w and w in text) / len(words) >= 0.85


FORM_WORDS = re.compile(r'ห้างหุ้นส่วนจำกัด|ห้างหุ้นส่วนสามัญ|ห้างหุ้นส่วน|บริษัท|จำกัด|มหาชน|หจก\.?|บจก\.?|บมจ\.?|[()\s]')


def _core(name):
    return FORM_WORDS.sub('', BRANCH_TAIL.sub('', name or ''))


def _edits(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def near_miss(read, api):
    """The read name is the API name with a small misreading (1-2 characters, at most a fifth of the name), company
    words, spaces and branch left out. Equal cores (spacing only) and other names (renamed companies) are not."""
    a, b = _core(read), _core(api)
    if len(a) < 4 or len(b) < 4 or a == b:
        return False
    d = _edits(a, b)
    return d <= 2 and d * 5 <= max(len(a), len(b))


HOUSE_NO = re.compile(r'^(?:เลขที่\s*)?(\d+(?:/\d+)?(?:-\d+)?)')
POSTCODE = re.compile(r'(\d{5})\s*$')


ABBR = ((r'ตำบล', 'ต.'), (r'อำเภอ', 'อ.'), (r'จังหวัด', 'จ.'), (r'ถนน', 'ถ.'), (r'ซอย', 'ซ.'), (r'หมู่ที่', 'หมู่'),
        (r'กรุงเทพมหานคร|กรุงเทพฯ|กทม\.?', 'กทม'), (r'^เลขที่', ''))


def _addr_key(a):
    a = (a or '').strip()
    for rx, to in ABBR:
        a = re.sub(rx, to, a)
    return re.sub(r'[\s.]', '', a)


def same_place(read, api):
    """The read address is the API (registered) address misread: the same house number and postcode, a real
    difference (not abbreviations or spacing) and nothing the API leaves out (หมู่)."""
    h1, h2 = HOUSE_NO.match((read or '').strip()), HOUSE_NO.match((api or '').strip())
    p1, p2 = POSTCODE.search(read or ''), POSTCODE.search(api or '')
    if not (h1 and h2 and p1 and p2 and h1.group(1) == h2.group(1) and p1.group(1) == p2.group(1)):
        return False
    if 'หมู่' in read and 'หมู่' not in api:
        return False
    return _addr_key(read) != _addr_key(api)


def enrich_records(rec, schema, task, changes, page=None):
    """Party records (creditor/debtor registers, 1.1.1). Thai marks split by PDF fonts are cleaned first. Then a
    record with a valid tax ID found by the entrepreneur API takes the API value only for a field that is empty or
    that the page does not show (not sure): the name (printed branch kept), the address (a sub-branch keeps its own
    unless empty: the API holds the head office) and PersonType. A value the page shows is never changed."""
    from . import v2_register as G
    from . import v2_validate as V
    from .v2_exceptions import note
    found = _party_shape(schema)
    if not found or not isinstance(rec, dict):
        return
    path, keys, is_list = found
    node = rec
    for k in path:
        node = node.get(k) if isinstance(node, dict) else None
    if is_list and not isinstance(node, list) or not is_list and not isinstance(node, dict):
        return
    base = '.'.join(path)
    if not is_list:  # one party as a flat object (a single-creditor invoice read for 1.1.1)
        node, base = [node], base + '#'
    nk, tk, ak, pk = keys['name'], keys['tax'], keys['addr'], keys['ptype']
    for i, r in enumerate(node):
        if not isinstance(r, dict):
            continue
        for k in (nk, ak):
            if k and isinstance(r.get(k), str) and (c := G.clean_thai(r[k])) != r[k]:
                changes.append(note(_field(base, i, k), r[k], c, 'thai_marks_fixed', 'pdf_text'))
                r[k] = c
    if not tk or not os.getenv('ENTREPRENEUR_API_KEY'):
        return
    blank = lambda v: not (isinstance(v, str) and v.strip())
    need = {}
    for i, r in enumerate(node):
        tid = V.tax_id_digits(str(r.get(tk) or '').split('/')[0]) if isinstance(r, dict) else None
        if not tid:
            continue
        # a name that is only a branch word ('สำนักงานใหญ่') or company words is not a name
        name_unsure = bool(nk) and (blank(r.get(nk)) or len(_core(r[nk])) < 2 or not _sure_name(r[nk], page))
        name_check = bool(nk) and not name_unsure  # shown: still checked for a small misreading against the API
        addr_unsure = bool(ak) and (blank(r.get(ak)) or not _sure_address(r[ak], page))
        ptype_empty = bool(pk) and blank(r.get(pk))
        addr_check = bool(ak) and not addr_unsure
        if name_unsure or name_check or addr_unsure or addr_check or ptype_empty:
            need[i] = (tid, name_unsure, addr_unsure, ptype_empty)
    if not need:
        return
    from concurrent.futures import ThreadPoolExecutor
    wanted = sorted({t for t, *_ in need.values()})
    with ThreadPoolExecutor(int(os.getenv('ENTREPRENEUR_CONCURRENCY', '4'))) as ex:
        got = dict(zip(wanted, ex.map(lookup, wanted)))
    mapping = G.ptype_mapping(task)
    for i, (tid, name_unsure, addr_unsure, ptype_empty) in need.items():
        hit = got.get(tid)
        if not hit:
            continue
        r, (ename, eaddr) = node[i], hit
        tail, sub = _branch(r.get(nk), r.get(tk))
        if ename and (name_unsure or near_miss(r.get(nk), ename)):
            keep = tail and tail not in ename and len(_core(r.get(nk))) >= 2  # a branch word read alone is no branch
            new = f'{ename} {tail}'.strip() if keep else ename
            if new != r.get(nk):
                changes.append(note(_field(base, i, nk), r.get(nk), new, 'name_from_entrepreneur_api', 'entrepreneur_api'))
                r[nk] = new
        # unsure, or shown but the same house number and postcode as the API one (OCR misread the street/building)
        if eaddr and r.get(ak) != eaddr and (blank(r.get(ak)) or not sub) and (addr_unsure or same_place(r.get(ak), eaddr)):
            changes.append(note(_field(base, i, ak), r.get(ak), eaddr, 'address_from_entrepreneur_api', 'entrepreneur_api'))
            r[ak] = eaddr
        if ptype_empty and mapping and ename:
            changes.append(note(_field(base, i, pk), r.get(pk), mapping[1], 'person_type_from_entrepreneur_api', 'entrepreneur_api'))
            r[pk] = mapping[1]
