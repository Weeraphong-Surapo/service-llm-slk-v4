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
from contextvars import ContextVar

LOG = logging.getLogger(__name__)
_lock = threading.Lock()
DEFAULT_URL = 'https://seminar2515.com/api/entrepreneurs'
# (source, user) of the job being read, for the not-found history (set by the extract pipeline)
MISS_CONTEXT: ContextVar = ContextVar('entrepreneur_miss_context', default=(None, None))


def _miss(tax_id, name, status, note=None):
    from . import v2_misses
    source, user = MISS_CONTEXT.get()
    v2_misses.record(tax_id, name, status, note, source, user)


def known_missing(tax_id):
    """The API answered 404 for this tax ID (cached), as opposed to an unreachable API."""
    path = _path()
    if not tax_id or not path or not os.path.exists(path):
        return False
    try:
        with _lock, closing(_db(path)) as c:
            row = c.execute('SELECT data FROM entrepreneurs2 WHERE tax_id=?', (tax_id,)).fetchone()
        return bool(row) and row[0] is None
    except sqlite3.Error:
        return False
HAS_FORM = re.compile(r'^(บริษัท|บจก|บมจ|ห้างหุ้นส่วน|หจก|ห้างหุ้นส่วนสามัญ)')


def _path():
    from .v2_registry import _path as registry_path
    return registry_path()


def _db(path):
    c = sqlite3.connect(path, timeout=10)
    # one JSON row per tax ID (the earlier 'entrepreneurs' table held only name/address and is no longer read)
    c.execute('CREATE TABLE IF NOT EXISTS entrepreneurs2(tax_id TEXT PRIMARY KEY, data TEXT, fetched REAL)')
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


def _with_form(name, kind):
    return full_name({'legal_name': name, 'juristic_type': kind}) if name else None


def _phone(v):
    v = re.sub(r'\s+', ' ', str(v or '')).strip()
    d = re.sub(r'\D', '', v)
    return v if len(d) >= 6 and not re.fullmatch(r'(\d)\1+', d) else None  # '0', blanks and placeholders (999999999)


def parse(data):
    """The parts of an API record used here: Thai name with its form word, address with postcode, phone, email,
    English name, earlier names and the VAT branches by 5-digit code."""
    kind = str(data.get('juristic_type') or '').strip()
    names = [_with_form(n, kind) for n in (data.get('former_names') or [])]
    names += [_with_form(h.get('name'), kind) for h in (data.get('name_history') or []) if isinstance(h, dict)]
    branches = {}
    for e in ((data.get('vat') or {}).get('establishments') or []):
        if isinstance(e, dict) and re.fullmatch(r'\d{5}', str(e.get('branch_code') or '')):
            branches[e['branch_code']] = {'name': re.sub(r'\s+', ' ', str(e.get('name') or '')).strip() or None,
                                          'label': e.get('branch_label'), 'address': clean_address(e.get('address')),
                                          'telephone': _phone(e.get('telephone'))}
    name = full_name(data)
    return {'name': name, 'address': clean_address(data.get('address')), 'phone': _phone(data.get('phone')),
            'email': (str(data.get('email')).strip() or None) if data.get('email') else None,
            'name_en': data.get('name_en') or None,
            'other_names': sorted({n for n in names if n and n != name}), 'branches': branches}


def _cached(c, tax_id):
    row = c.execute('SELECT data, fetched FROM entrepreneurs2 WHERE tax_id=?', (tax_id,)).fetchone()
    if not row:
        return None
    data, at = row
    ttl = float(os.getenv('ENTREPRENEUR_CACHE_DAYS', '30')) if data else 1.0
    if time.time() - at >= ttl * 86400:
        return None
    got = json.loads(data) if data else {}
    if got:  # rows cached before a rule change: the phone checks again
        got['phone'] = _phone(got.get('phone'))
        for b in (got.get('branches') or {}).values():
            b['telephone'] = _phone(b.get('telephone'))
    return got


def _fetch(tax_id):
    """The parsed API record; None when it has no such ID; raises on any other failure."""
    key = os.getenv('ENTREPRENEUR_API_KEY')
    url = (os.getenv('ENTREPRENEUR_API_URL') or DEFAULT_URL).rstrip('/') + '/' + tax_id
    req = urllib.request.Request(url, headers={'accept': 'application/json', 'X-API-Key': key})
    try:
        with urllib.request.urlopen(req, timeout=float(os.getenv('ENTREPRENEUR_TIMEOUT', '8'))) as r:
            data = json.load(r).get('data') or {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return parse(data) if data else None


def info(tax_id):
    """The parsed record for a valid tax ID (see parse), or None when unknown or the API is off or unreachable."""
    if not tax_id or not os.getenv('ENTREPRENEUR_API_KEY') or not re.fullmatch(r'\d{13}', tax_id):
        return None
    path = _path()
    if path and os.path.exists(path):
        try:
            with _lock, closing(_db(path)) as c:
                hit = _cached(c, tax_id)
            if hit is not None:
                return hit if hit.get('name') else None
        except (sqlite3.Error, ValueError):
            pass
    try:
        got = _fetch(tax_id)
    except Exception as e:  # network, timeout, bad JSON, 401/5xx: skip this time, try again on the next page
        LOG.warning('entrepreneur lookup failed for %s: %s', tax_id[:4] + '*' * 9, e.__class__.__name__)
        return None
    if isinstance(got, tuple):  # (name, address)
        got = {'name': got[0], 'address': got[1]} if got[0] else None
    if path:
        try:
            with _lock, closing(_db(path)) as c, c:
                c.execute('INSERT OR REPLACE INTO entrepreneurs2 VALUES(?,?,?)',
                          (tax_id, json.dumps(got, ensure_ascii=False) if got else None, time.time()))
        except sqlite3.Error:
            LOG.warning('entrepreneur cache write failed', exc_info=True)
    if got and got.get('name'):
        from . import v2_misses
        v2_misses.resolve(tax_id=tax_id)
        return got
    return None


def _search_db(path):
    c = _db(path)
    c.execute('CREATE TABLE IF NOT EXISTS entrepreneur_search(query TEXT PRIMARY KEY, data TEXT, fetched REAL)')
    return c


def search(name):
    """[(tax ID, full name)] the API finds for a name (first page), [] when none; None when off or unreachable."""
    q = re.sub(r'\s+', ' ', FORM_WORDS_SPACED.sub(' ', BRANCH_TAIL.sub('', name or ''))).strip()
    if len(q.replace(' ', '')) < 3 or not os.getenv('ENTREPRENEUR_API_KEY'):
        return None
    path = _path()
    if path and os.path.exists(path):
        try:
            with _lock, closing(_search_db(path)) as c:
                row = c.execute('SELECT data, fetched FROM entrepreneur_search WHERE query=?', (q,)).fetchone()
            if row and time.time() - row[1] < float(os.getenv('ENTREPRENEUR_CACHE_DAYS', '30')) * 86400:
                return [tuple(x) for x in json.loads(row[0])]
        except (sqlite3.Error, ValueError):
            pass
    import urllib.parse
    url = (os.getenv('ENTREPRENEUR_API_URL') or DEFAULT_URL).rstrip('/') + '?' + urllib.parse.urlencode({'name': q})
    req = urllib.request.Request(url, headers={'accept': 'application/json', 'X-API-Key': os.getenv('ENTREPRENEUR_API_KEY')})
    try:
        with urllib.request.urlopen(req, timeout=float(os.getenv('ENTREPRENEUR_TIMEOUT', '8'))) as r:
            rows = json.load(r).get('data') or []
    except urllib.error.HTTPError as e:
        if e.code not in (404, 422):
            LOG.warning('entrepreneur search failed: HTTP %s', e.code)
            return None
        rows = []
    except Exception as e:
        LOG.warning('entrepreneur search failed: %s', e.__class__.__name__)
        return None
    hits = [(str(x.get('registration')), full_name(x)) for x in rows if isinstance(x, dict)
            and re.fullmatch(r'\d{13}', str(x.get('registration') or '')) and full_name(x)]
    if path:
        try:
            with _lock, closing(_search_db(path)) as c, c:
                c.execute('INSERT OR REPLACE INTO entrepreneur_search VALUES(?,?,?)', (q, json.dumps(hits, ensure_ascii=False), time.time()))
        except sqlite3.Error:
            LOG.warning('entrepreneur cache write failed', exc_info=True)
    return hits


def by_name(name):
    """The tax ID of the one company whose name is the read name (company words and spacing aside, or 1-2
    characters off); None when no hit or several (another company with a like name must not get its ID)."""
    from .v2_register import PERSON
    if not isinstance(name, str):
        return None
    if PERSON.match(name.strip()):
        _miss(None, name, 'not_found', 'บุคคลธรรมดา ไม่อยู่ในฐานข้อมูลนิติบุคคล')
        return None  # the API holds juristic persons only
    hits = search(name)
    if hits is None:
        return None  # API off or unreachable: nothing known
    exact = {t for t, n in hits if _core(n) == _core(name)}
    near = {t for t, n in hits if near_miss(name, n)}
    found = exact if exact else near
    if len(found) == 1:
        from . import v2_misses
        v2_misses.resolve(name=name)
        return next(iter(found))
    if len(found) > 1:
        _miss(None, name, 'many', 'ชื่อตรงกันหลายราย: ' + ', '.join(sorted(found)[:5]))
    else:
        _miss(None, name, 'not_found', f'ไม่มีชื่อที่ตรงกัน (ชื่อใกล้เคียง {len(hits)} ราย)' if hits else 'ไม่พบชื่อนี้')
    return None


def lookup(tax_id):
    """(name, address) for a valid tax ID, or None."""
    got = info(tax_id)
    return (got['name'], got.get('address')) if got else None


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
    def with_addr(keys, props):  # debtor schemas (2.1.1) name it BillAddress, and ask for EmailAddress
        if not keys['addr']:
            keys = {**keys, 'addr': next((k for k in props if PARTY_ADDR.fullmatch(k)), None)}
        return {**keys, 'email': next((k for k in props if re.fullmatch(r'e_?mail(_?address)?', k, re.I)), None)}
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


FORM_WORDS_SPACED = re.compile(r'ห้างหุ้นส่วนจำกัด|ห้างหุ้นส่วนสามัญ|ห้างหุ้นส่วน|บริษัท|จำกัด|\(?มหาชน\)?|หจก\.?|บจก\.?|บมจ\.?')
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


BRANCH_NO = re.compile(r'สาขา(?:ที่)?\s*(?:เลขที่)?\s*(\d{1,5})\b|branch\s*(?:no\.?)?\s*(\d{1,5})\b', re.I)
LATIN_FORM = re.compile(r'\b(co|company|ltd|limited|public|pcl|corporation|corp|inc|the)\b|[^a-z0-9]', re.I)


def branch_code(name, tax):
    """The 5-digit branch the document prints: /00005 after the tax ID, or 'สาขาที่ 5' / '(สาขา 00005)' in the name."""
    if isinstance(tax, str) and '/' in tax and re.fullmatch(r'\d{1,5}', (c := tax.split('/', 1)[1].strip())):
        return c.zfill(5)
    if isinstance(name, str):
        if 'สำนักงานใหญ่' in name or re.search(r'head\s*office', name, re.I):
            return '00000'
        if m := BRANCH_NO.search(name):
            return (m.group(1) or m.group(2)).zfill(5)
    return None


def _branch_by_name(tail, branches):
    """A sub-branch printed by name only ('สาขาพระราม 2'): the one VAT branch whose name holds that name."""
    from . import v2_validate as V
    key = V.fold(re.sub(r'^\(?\s*สาขา(ที่)?', '', tail or '').strip(' ()'))
    if len(key) < 3:
        return None
    hits = [b for c, b in branches.items() if c != '00000' and key in V.fold(b.get('name') or '')]
    return hits[0] if len(hits) == 1 else None


def same_party(read, api):
    """The read name is one of the API's names (now, earlier or English): equal, contained or a small misreading."""
    if not isinstance(read, str) or not read.strip():
        return True  # nothing to compare
    a = _core(read)
    for n in [api.get('name')] + list(api.get('other_names') or []):
        b = _core(n)
        if n and (a == b or near_miss(read, n) or (min(len(a), len(b)) >= 4 and (a in b or b in a))):
            return True
    if api.get('name_en') and not re.search(r'[\u0e01-\u0e5b]', read):
        x, y = LATIN_FORM.sub('', read.lower()), LATIN_FORM.sub('', api['name_en'].lower())
        return bool(x and y and (x == y or (min(len(x), len(y)) >= 4 and (x in y or y in x)) or _edits(x, y) <= 2))
    return False


def _buyer_task(task):
    head = (task or '')[:300]
    return bool(re.search(r'ลูกหนี้|ลูกค้า|ผู้ซื้อ|sold\s*to|bill\s*to|customer', head, re.I)) and 'เจ้าหนี้' not in head


def _digits(s):
    return re.sub(r'\D', '', s or '')


def _issuer_phone(value, page):
    """A number in the value is printed in the page header (top quarter) outside the customer box: the issuer's."""
    from .v2_verify import _customer_box, _inside
    box = _customer_box(page)
    nums = {d[-8:] for d in re.findall(r'\d{8,}', re.sub(r'(?<=\d)[\s-](?=\d)', '', value or ''))}
    if not nums:
        return False
    head = [_digits(b.text) for b in page.blocks if b.bbox[3] <= page.height * 0.25 and not (box and _inside(b, box))]
    return any(n in h for n in nums for h in head)


FIELD_TH = {'name': 'ชื่อ', 'tax': 'เลขภาษี', 'addr': 'ที่อยู่', 'tel': 'โทรศัพท์', 'email': 'อีเมล', 'ptype': 'ประเภทบุคคล'}


def _summary(rec, notes):
    """Tell the reviewer, in assistant_message, which fields came from the entrepreneur database or were removed."""
    api = [n for n in notes if n.get('source') == 'entrepreneur_api']
    gone = [n for n in notes if n.get('reason') == 'issuer_phone_removed']
    if not (api or gone) or not isinstance(rec, dict) or 'assistant_message' not in rec:
        return
    fields = lambda ns: ', '.join(dict.fromkeys(re.sub(r'^.*[.\]]', '', n['field']) for n in ns))
    parts = []
    if api:
        rows = {re.search(r'\[(\d+)\]', n['field']).group(1) for n in api if re.search(r'\[(\d+)\]', n['field'])}
        where = f' ({len(rows)} รายการ)' if rows else ''
        parts.append(f'เติม/แก้จากฐานข้อมูลผู้ประกอบการตามเลขภาษี{where}: {fields(api)}')
        if any(n['reason'] == 'tax_id_from_entrepreneur_name_search' for n in api):
            k = sum(1 for n in api if n['reason'] == 'tax_id_from_entrepreneur_name_search')
            parts.append(f'เลขภาษี {k} รายการไม่มีในเอกสาร ได้จากการค้นชื่อในฐานข้อมูล ควรตรวจสอบ')
    if gone:
        parts.append('ลบโทรศัพท์ที่เป็นเบอร์ของผู้ออกเอกสาร (หัวกระดาษ) ออกจากข้อมูลลูกหนี้')
    msg = ' | '.join(parts)
    cur = rec.get('assistant_message')
    rec['assistant_message'] = f'{cur.rstrip()}\n{msg}' if isinstance(cur, str) and cur.strip() else msg


def enrich_records(rec, schema, task, changes, page=None):
    """Party records (1.1.1 creditors, 2.1.1 debtors; a register list or one flat object). Thai marks split by PDF
    fonts are cleaned first. Then a record with a valid tax ID found by the entrepreneur API takes the API value only
    for a field that is empty or not sure: the name when the page does not show it or shows it 1-2 characters off
    (printed branch kept), the address when the page does not show it or shows a misreading of the same house
    number and postcode (the printed branch's VAT address for a branch), telephone/email and PersonType when empty.
    A record whose printed name is none of the company's names (now, earlier, English) takes nothing."""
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
    blank = lambda v: not (isinstance(v, str) and v.strip())
    first = len(changes)
    mapping = G.ptype_mapping(task)
    if pk and mapping:
        # an empty PersonType: from the name's title or company word, else a personal ID (first digit 1-8; juristic
        # IDs start with 0) for a name with neither (a sole trader's shop name)
        for i, r in enumerate(node):
            if not isinstance(r, dict) or pk not in r or not blank(r.get(pk)):
                continue
            t = G.person_type(r.get(nk)) if nk else None
            reason = 'person_type_from_name'
            if t is None and tk and (d := V.tax_id_digits(str(r.get(tk) or '').split('/')[0])) and d[0] in '12345678':
                t, reason = '0', 'person_type_from_personal_id'
            if t is not None:
                changes.append(note(_field(base, i, pk), r.get(pk), mapping[0] if t == '0' else mapping[1], reason, 'rule'))
                r[pk] = mapping[0] if t == '0' else mapping[1]
    telk, mailk = keys.get('tel'), keys.get('email')
    if telk and page is not None and _buyer_task(task):
        for i, r in enumerate(node):
            if isinstance(r, dict) and not blank(r.get(telk)) and _issuer_phone(r[telk], page):
                changes.append(note(_field(base, i, telk), r[telk], None, 'issuer_phone_removed', 'ocr'))
                r[telk] = None  # the seller's number from the page header, not the debtor's
    if not tk or not os.getenv('ENTREPRENEUR_API_KEY'):
        _summary(rec, changes[first:])
        return
    # no tax ID printed: the one company the API finds by the read name gives it
    ask = {i: r[nk] for i, r in enumerate(node) if isinstance(r, dict) and nk and not blank(r.get(nk)) and blank(r.get(tk))
           and len(_core(r[nk])) >= 3}
    if ask:
        from concurrent.futures import ThreadPoolExecutor
        ctx = MISS_CONTEXT.get()
        def named(n):  # worker threads do not inherit the job's context: carry the history source/user over
            MISS_CONTEXT.set(ctx)
            return by_name(n)
        with ThreadPoolExecutor(int(os.getenv('ENTREPRENEUR_CONCURRENCY', '4'))) as ex:
            ids = dict(zip(ask, ex.map(named, ask.values())))
        for i, tid in ids.items():
            if tid:
                changes.append(note(_field(base, i, tk), node[i].get(tk), tid, 'tax_id_from_entrepreneur_name_search', 'entrepreneur_api'))
                node[i][tk] = tid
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
        contact_empty = any(k and blank(r.get(k)) for k in (keys.get('tel'), keys.get('email')))
        if name_unsure or name_check or addr_unsure or addr_check or ptype_empty or contact_empty:
            need[i] = (tid, name_unsure, addr_unsure, ptype_empty)
    if not need:
        _summary(rec, changes[first:])
        return
    from concurrent.futures import ThreadPoolExecutor
    wanted = sorted({t for t, *_ in need.values()})
    with ThreadPoolExecutor(int(os.getenv('ENTREPRENEUR_CONCURRENCY', '4'))) as ex:
        got = dict(zip(wanted, ex.map(info, wanted)))
    for i, (tid, name_unsure, addr_unsure, ptype_empty) in need.items():
        api = got.get(tid)
        r = node[i]
        if not api:
            if known_missing(tid):
                _miss(tid, r.get(nk) if nk else None, 'not_found')
            continue
        # a name the page shows that is none of the company's names: the tax ID belongs to someone else (misread or
        # the other party's), so nothing is taken from it
        if not name_unsure and not same_party(r.get(nk), api):
            LOG.info('entrepreneur record skipped: printed name is not the tax ID owner (%s)', tid[:4] + '*' * 9)
            _miss(tid, r.get(nk), 'name_mismatch', f"เจ้าของเลขภาษีคือ {api.get('name')}")
            continue
        ename = api.get('name')
        tail, sub = _branch(r.get(nk), r.get(tk))
        code = branch_code(r.get(nk), r.get(tk))
        branches = api.get('branches') or {}
        br = branches.get(code) if code else (_branch_by_name(tail, branches) if sub else None)
        if code == '00000' or not sub:
            eaddr, etel = api.get('address'), api.get('phone')
        elif br:  # the printed branch, found among the VAT branches
            eaddr, etel, sub = br.get('address'), br.get('telephone'), False
        else:  # a sub-branch the API does not list: its own address and phone are unknown
            eaddr, etel = api.get('address'), None
        def put(k, new, reason):
            changes.append(note(_field(base, i, k), r.get(k), new, reason, 'entrepreneur_api'))
            r[k] = new
        if nk and ename and (name_unsure or near_miss(r.get(nk), ename)):
            keep = tail and tail not in ename and len(_core(r.get(nk))) >= 2  # a branch word read alone is no branch
            new = f'{ename} {tail}'.strip() if keep else ename
            if new != r.get(nk):
                put(nk, new, 'name_from_entrepreneur_api')
        # unsure, or shown but the same house number and postcode as the API one (OCR misread the street/building)
        if ak and eaddr and r.get(ak) != eaddr and (blank(r.get(ak)) or not sub) and (addr_unsure or same_place(r.get(ak), eaddr)):
            put(ak, eaddr, 'address_from_entrepreneur_api')
        if telk and etel and blank(r.get(telk)):
            put(telk, etel, 'telephone_from_entrepreneur_api')
        if mailk and api.get('email') and blank(r.get(mailk)):
            put(mailk, api['email'], 'email_from_entrepreneur_api')
        if ptype_empty and mapping and ename:
            put(pk, mapping[1], 'person_type_from_entrepreneur_api')
    _summary(rec, changes[first:])
