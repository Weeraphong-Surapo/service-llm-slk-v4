"""Rules the caller's own prompt defines, applied after the VLM read (V2_ENFORCE=1).

The VLM follows formulas and formats less reliably than it reads. Where the task text spells out a
computation or a format, the server applies it to the values the VLM read:

* credit days and tax rates are plain numbers ("30 Days" -> "30", "7.00%" -> "7");
* thousands separators are removed when the task says so;
* Buddhist-era years are converted when the task says so (ลบ 543 / แปลงเป็น ค.ศ. / Gregorian);
* due date = document date + credit days;
* per-line VAT = line amount x rate, rounded, the rounding difference put on the last line so the
  lines add up to the printed VAT; net = before-tax + VAT;
* an empty item name takes the item description the VLM read into a hidden key (see add_hidden_item).

Every change is recorded in the corrections trail with source 'rule'.
"""
import datetime as dt
import os
import re
from decimal import ROUND_HALF_UP, Decimal

from .v2_exceptions import note

CREDIT_KEY = re.compile(r'^credit_?days?$', re.I)
RATE_KEY = re.compile(r'^(tax|vat)_?rate$', re.I)
DOC_DATE_KEY = re.compile(r'^(doc|document|invoice)_?date$', re.I)
DUE_KEY = re.compile(r'^due_?date$', re.I)
DATE_KEY = re.compile(r'(^|_)date$|date$', re.I)
BEFORE_KEY = re.compile(r'^before_?tax(_amount)?$', re.I)
TAXAMT_KEY = re.compile(r'^(tax|vat)_?amount$', re.I)
NET_KEY = re.compile(r'^net_?amount$', re.I)
NAME_KEY = re.compile(r'^(item_?)?name$', re.I)
DESC_KEY = re.compile(r'desc|รายการ|รายละเอียด', re.I)
AMOUNT_KEY = re.compile(r'amount|price|total|sum|cost|vat|tax_?amount|ยอด|จำนวนเงิน|ราคา', re.I)

NO_COMMAS = re.compile(r'ตัดจุลภาค|ไม่มีตัวคั่นหลักพัน|no\s+thousands\s+separators?|without\s+thousands', re.I)
GREGORIAN = re.compile(r'ลบ\s*543|แปลง\S{0,6}\s*ค\.\s*ศ|เป็น\s*ค\.\s*ศ\.|\bGregorian\b', re.I)
DMY = re.compile(r'^\s*(\d{1,2})([/.-])(\d{1,2})\2(\d{4})\s*$')
YMD = re.compile(r'^\s*(\d{4})-(\d{2})-(\d{2})\s*$')
COMMA_NUM = re.compile(r'^\s*-?\d{1,3}(,\d{3})+(\.\d+)?\s*$')
PLAIN_NUM = re.compile(r'^\s*-?\d+(\.\d+)?\s*$')
HIDDEN_ITEM = '_item_description'


def _nodes(rec, path=()):
    """(path, dict) for every object in the record, items included."""
    if isinstance(rec, dict):
        yield path, rec
        for k, v in rec.items():
            yield from _nodes(v, path + (k,))
    elif isinstance(rec, list):
        for i, v in enumerate(rec):
            yield from _nodes(v, path + (i,))


def _p(path, key):
    out = ''
    for x in path + (key,):
        out += f'[{x}]' if isinstance(x, int) else ('.' if out else '') + str(x)
    return out


def _set(node, path, key, new, reason, changes):
    if node[key] != new:
        changes.append(note(_p(path, key), node[key], new, reason, 'rule'))
        node[key] = new


def _dec(v):
    if type(v) in (int, float):
        return Decimal(str(v))
    if isinstance(v, str) and (PLAIN_NUM.fullmatch(v) or COMMA_NUM.fullmatch(v)):
        return Decimal(v.replace(',', '').strip())
    return None


def _fmt(old, x):
    """x written like the field's old value (number or text, its decimals and separators)."""
    if not isinstance(old, str):
        return float(x) if isinstance(old, float) or x != x.to_integral() else int(x)
    places = len(old.strip().split('.')[1]) if '.' in old else 2
    return f'{x:,.{places}f}' if ',' in old else f'{x:.{places}f}'


def plain_numbers(rec, changes):
    for path, node in _nodes(rec):
        for k, v in list(node.items()):
            if not isinstance(k, str) or not isinstance(v, str):
                continue
            if CREDIT_KEY.search(k):
                m = re.fullmatch(r'\s*(\d{1,3})\s*(days?|วัน|d)?\.?\s*', v, re.I)
                if m and m.group(2):
                    _set(node, path, k, m.group(1), 'credit_days_as_number', changes)
            elif RATE_KEY.search(k):
                m = re.fullmatch(r'\s*(\d{1,2})(\.0+)?\s*%?\s*', v)
                if m and (m.group(2) or '%' in v):
                    _set(node, path, k, m.group(1), 'tax_rate_as_number', changes)


def strip_commas(rec, changes):
    for path, node in _nodes(rec):
        for k, v in list(node.items()):
            if isinstance(k, str) and isinstance(v, str) and COMMA_NUM.fullmatch(v) and AMOUNT_KEY.search(k):
                _set(node, path, k, v.replace(',', '').strip(), 'thousands_separator_removed', changes)


def _parse(v):
    """(date, era offset, style) for dd/mm/yyyy or yyyy-mm-dd text; None otherwise."""
    if not isinstance(v, str):
        return None
    m = DMY.fullmatch(v)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(3)), int(m.group(4))
        style = ('dmy', m.group(2), len(m.group(1)) == 2 or d >= 10)
    else:
        m = YMD.fullmatch(v)
        if not m:
            return None
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        style = ('ymd', '-', True)
    era = 543 if y >= 2400 else 0
    try:
        return dt.date(y - era, mo, d), era, style
    except ValueError:
        return None


def _write(date, era, style):
    y = date.year + era
    if style[0] == 'ymd':
        return f'{y:04d}-{date.month:02d}-{date.day:02d}'
    return f'{date.day:02d}{style[1]}{date.month:02d}{style[1]}{y:04d}'


def gregorian(rec, changes):
    for path, node in _nodes(rec):
        for k, v in list(node.items()):
            if isinstance(k, str) and DATE_KEY.search(k):
                got = _parse(v)
                if got and got[1]:
                    _set(node, path, k, _write(got[0], 0, got[2]), 'buddhist_year_to_gregorian', changes)


def due_dates(rec, changes):
    """Due date = document date + credit days, in each object holding all three fields."""
    for path, node in _nodes(rec):
        keys = {n: next((k for k in node if isinstance(k, str) and rx.search(k)), None)
                for n, rx in (('doc', DOC_DATE_KEY), ('credit', CREDIT_KEY), ('due', DUE_KEY))}
        if not all(keys.values()):
            continue
        base = _parse(node[keys['doc']])
        c = node[keys['credit']]
        days = int(c) if isinstance(c, int) or (isinstance(c, str) and c.strip().isdigit()) else None
        if base is None or days is None or not 0 <= days <= 365:
            continue
        due = _write(base[0] + dt.timedelta(days=days), base[1], base[2])
        _set(node, path, keys['due'], due, 'due_date_is_document_date_plus_credit_days', changes)


def line_vat(rec, changes):
    """Per-line VAT and net amounts from the line's before-tax amount, adding up to the printed VAT."""
    header = _header(rec)
    if header is None:
        return
    hpath, head = header
    rate = _dec(head.get(next((k for k in head if RATE_KEY.search(k)), ''), None)) or Decimal(7)
    vat_k = next((k for k in head if TAXAMT_KEY.search(k)), None)
    vat = _dec(head.get(vat_k)) if vat_k else None
    for lk, lines in rec.items():
        if not (isinstance(lines, list) and lines and all(isinstance(x, dict) for x in lines)):
            continue
        keys = {n: next((k for k in lines[0] if rx.search(k)), None) for n, rx in (('before', BEFORE_KEY), ('tax', TAXAMT_KEY), ('net', NET_KEY))}
        if not all(keys.values()):
            continue
        bases = [_dec(x.get(keys['before'])) for x in lines]
        if any(b is None for b in bases):
            continue
        taxes = [(b * rate / 100).quantize(Decimal('0.01'), ROUND_HALF_UP) for b in bases]
        if vat is not None:
            diff = vat - sum(taxes)
            last = max((i for i, b in enumerate(bases) if b), default=None)
            # Only a rounding difference is spread; a larger gap means the lines or the VAT were misread:
            # then the line VAT stays as read and only net = before-tax + VAT is applied.
            if last is None or abs(diff) > Decimal('0.01') * max(1, len([b for b in bases if b])):
                for i, x in enumerate(lines):
                    t = _dec(x.get(keys['tax']))
                    if t is not None:
                        _set(x, (lk, i), keys['net'], _fmt(x[keys['net']], bases[i] + t) if x[keys['net']] is not None else f'{bases[i] + t:.2f}',
                             'line_net_is_before_tax_plus_vat', changes)
                continue
            taxes[last] += diff
        for i, x in enumerate(lines):
            p = (lk, i)
            _set(x, p, keys['tax'], _fmt(x[keys['tax']], taxes[i]) if x[keys['tax']] is not None else f'{taxes[i]:.2f}', 'line_vat_from_rate', changes)
            net = bases[i] + taxes[i]
            _set(x, p, keys['net'], _fmt(x[keys['net']], net) if x[keys['net']] is not None else f'{net:.2f}', 'line_net_is_before_tax_plus_vat', changes)


def _header(rec):
    for path, node in _nodes(rec):
        if any(isinstance(i, int) for i in path):
            continue
        if any(isinstance(k, str) and TAXAMT_KEY.search(k) for k in node) and any(isinstance(k, str) and BEFORE_KEY.search(k) for k in node):
            return path, node
    return None


def add_hidden_item(task, schema):
    """Items with a name field but no description field lose the printed row text when the task leaves the
    name empty. A hidden description key keeps it; fill_item_names uses it. Returns (task, schema, list key)."""
    props = schema.get('properties') or {}
    for k, v in props.items():
        if v.get('type') != 'array' or (v.get('items') or {}).get('type') != 'object':
            continue
        item = v['items']['properties']
        if any(NAME_KEY.search(x) for x in item) and not any(DESC_KEY.search(x) for x in item):
            if os.getenv('V2_HIDDEN_ITEM', '1') == '0':
                return task, schema, None
            import copy
            new = copy.deepcopy(schema)
            ip = new['properties'][k]['items']
            ip['properties'][HIDDEN_ITEM] = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
            ip['required'] = list(ip['properties'])
            hint = (f'(คำสั่งระบบ) {HIDDEN_ITEM} ในแต่ละแถวของ {k} คือข้อความรายการ/คำอธิบายสินค้าหรือบริการตามที่พิมพ์ในแถวนั้น '
                    'รวมบรรทัดที่พับต่อกัน ไม่รวมจำนวน ราคา และยอดเงิน')
            return hint + '\n\n' + task, new, k
    return task, schema, None


def fill_item_names(rec, key, changes):
    lines = rec.get(key) if isinstance(rec, dict) and key else None
    if not isinstance(lines, list):
        return
    for i, x in enumerate(lines):
        if not isinstance(x, dict):
            continue
        desc = x.pop(HIDDEN_ITEM, None)
        nk = next((k for k in x if NAME_KEY.search(k)), None)
        if nk and (x[nk] is None or (isinstance(x[nk], str) and not x[nk].strip())) and isinstance(desc, str) and desc.strip():
            new = re.sub(r'\s+', ' ', desc).strip()
            changes.append(note(f'{key}[{i}].{nk}', x[nk], new, 'item_name_from_printed_description', 'vlm+rule'))
            x[nk] = new


def enforce(rec, task, hidden_item=None):
    """Apply the task's own formulas and formats to one page result in place; return the change notes."""
    changes = []
    if not isinstance(rec, dict):
        return changes
    fill_item_names(rec, hidden_item, changes)
    if os.getenv('V2_ENFORCE', '1') == '0':
        return changes
    plain_numbers(rec, changes)
    if NO_COMMAS.search(task or ''):
        strip_commas(rec, changes)
    if GREGORIAN.search(task or '') and not re.search(r'ไม่(ต้อง)?แปลง|do\s+not\s+convert', task or '', re.I) and os.getenv('V2_ENFORCE_GREGORIAN', '1') != '0':
        gregorian(rec, changes)
    due_dates(rec, changes)
    line_vat(rec, changes)
    return changes
