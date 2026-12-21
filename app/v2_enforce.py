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


QTY_KEY = re.compile(r'^(qty|quantity|count|จำนวน)$', re.I)


def strip_commas(rec, changes):
    for path, node in _nodes(rec):
        for k, v in list(node.items()):
            if isinstance(k, str) and isinstance(v, str) and COMMA_NUM.fullmatch(v) and (AMOUNT_KEY.search(k) or QTY_KEY.search(k)):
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


def fill_line_before_tax(lines, lk, bk, head, changes):
    """Lines whose before-tax amount was not read take their amount less the line discount (the tax-exclusive rule),
    so that their VAT and net can follow. Only when every line has an amount and the bases add up to the printed
    before-tax amount to the cent: a misread line never gets a base made up to fit."""
    if all(_dec(x.get(bk)) is not None for x in lines):
        return
    ak = next((k for k in lines[0] if isinstance(k, str) and LINE_AMOUNT.search(k)), None)
    dk = next((k for k in lines[0] if isinstance(k, str) and re.search(r'^discount(_amount)?$', k, re.I)), None)
    hk = next((k for k in head if isinstance(k, str) and BEFORE_KEY.search(k)), None)
    target = _dec(head.get(hk)) if hk else None
    if not ak or target is None:
        return
    bases = []
    for x in lines:
        b = _dec(x.get(bk))
        if b is None:
            a = _dec(x.get(ak))
            if a is None:
                return
            b = a - ((_dec(x.get(dk)) or Decimal(0)) if dk else Decimal(0))
        bases.append(b)
    if abs(sum(bases) - target) > CENT:
        return
    for i, x in enumerate(lines):
        if _dec(x.get(bk)) is None:
            _set(x, (lk, i), bk, _fmt(x[ak], bases[i]) if isinstance(x[ak], str) else f'{bases[i]:.2f}', 'line_before_tax_is_amount_less_discount', changes)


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
        fill_line_before_tax(lines, lk, keys['before'], head, changes)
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


# Thai letters the readers swap on small print (one stroke or a tail apart).
CONFUSABLE = {frozenset(x) for x in ('ชซ', 'ขช', 'ขซ', 'ดต', 'บป', 'ผฝ', 'พฟ', 'ถภ', 'ฅค', 'ฃข')}
THAI_RUN = re.compile(r'[\u0E01-\u0E4E]{4,12}')


def task_terms(task):
    """Thai words the task spells out (e.g. a product word like ขายซาก)."""
    return sorted({w for w in THAI_RUN.findall(task or '')}, key=len, reverse=True)


def _near(a, b):
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return 0 < len(diff) <= 2 and all(frozenset(d) in CONFUSABLE for d in diff)


def task_spelling(rec, task, changes):
    """Item text that differs from a word written in the task only by swapped look-alike letters
    (ขายชาก for the task's ขายซาก) takes the task's spelling. A spelling the task itself uses is kept."""
    terms = task_terms(task)
    if not terms:
        return
    known = set(THAI_RUN.findall(task or ''))
    for path, node in _nodes(rec):
        if not any(isinstance(i, int) for i in path):
            continue
        for k, v in list(node.items()):
            if not isinstance(v, str) or AMOUNT_KEY.search(k) or not re.search(r'[\u0E01-\u0E4E]', v):
                continue
            new = v
            for t in terms:
                n = len(t)
                i = 0
                while i + n <= len(new):
                    seg = new[i:i + n]
                    if seg not in known and _near(seg, t) and not any(seg in w for w in known):
                        new = new[:i] + t + new[i + n:]; i += n
                    else:
                        i += 1
            if new != v:
                _set(node, path, k, new, 'spelling_from_task_term', changes)


BUYER_TAX_KEY = re.compile(r'^(buyer|customer|ar|debtor)_?tax_?(id|no)$', re.I)
BUYER_NAME_KEY = re.compile(r'^(buyer|customer|ar|debtor)_?name$', re.I)
AR_CODE_KEY = re.compile(r'^(ar|customer|debtor)_?code$', re.I)
AR_CODE_RULE = re.compile(r'(ArCode|รหัสลูก(หนี้|ค้า))\s*=\s*เลข(ประจำตัวผู้เสีย)?ภาษี|(^|\n)\s*-?\s*Code\s*=\s*เลข(ประจำตัวผู้เสีย)?ภาษี', re.I)
REGISTRY = re.compile(r'((?:บริษัท|ห้างหุ้นส่วน|หจก\.?|บจก\.?)[^()\n,;:]{2,80}?)\s*\(\s*(\d{13})\s*\)')
DOTTED = re.compile(r'^\s*(-?\d{1,3}(?:\.\d{3})+)\.(\d{2})\s*$')


def _tax_ok(v):
    d = re.sub(r'\D', '', v or '')
    if len(d) != 13:
        return None
    return d if (11 - sum(int(d[i]) * (13 - i) for i in range(12)) % 11) % 10 == int(d[12]) else None


def _damaged_copy(code, tid):
    """The code is the tax id with a digit lost, added or misread (017537000891 for 0107537000891): digits only, 10-14 of
    them, and within one insertion/deletion/substitution of the id. A real customer code of another shape never matches."""
    c = re.sub(r'[\s-]', '', code or '')
    if not c.isdigit() or c == tid or not 10 <= len(c) <= 14:
        return False
    if len(c) == len(tid):
        return sum(a != b for a, b in zip(c, tid)) == 1
    short, long_ = sorted((c, tid), key=len)
    return len(long_) - len(short) == 1 and any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def debtor(rec, task, changes):
    """ArCode = buyer tax ID when the task says so; buyer name from customers the task lists as NAME (tax ID)."""
    reg = {}
    for name, tid in REGISTRY.findall(task or ''):
        reg.setdefault(tid, re.sub(r'\s+', ' ', name).strip())
    for path, node in _nodes(rec):
        if any(isinstance(i, int) for i in path):
            continue
        tk = next((k for k in node if isinstance(k, str) and BUYER_TAX_KEY.search(k)), None)
        tid = _tax_ok(node.get(tk)) if tk and isinstance(node.get(tk), str) else None
        if not tid:
            continue
        ck = next((k for k in node if isinstance(k, str) and AR_CODE_KEY.search(k)), None)
        if ck and AR_CODE_RULE.search(task or ''):
            cur = node.get(ck)
            if not (cur or '').strip():
                _set(node, path, ck, tid, 'ar_code_is_buyer_tax_id', changes)
            elif isinstance(cur, str) and _damaged_copy(cur, tid):
                _set(node, path, ck, tid, 'ar_code_digit_lost_from_buyer_tax_id', changes)
        nk = next((k for k in node if isinstance(k, str) and BUYER_NAME_KEY.search(k)), None)
        if nk and tid in reg and not (node.get(nk) or '').strip():
            _set(node, path, nk, reg[tid], 'buyer_name_from_task_customer_list', changes)


LOST_POINT = re.compile(r'^\s*(-?\d{1,3}(?:,\d{3})*),(\d{3})(\d{2})\s*$')      # 113,26699 -> 113,266.99
DASH_CENTS = re.compile(r'^\s*(-?\d{1,3}(?:,\d{3})*|-?\d+)\s*\.\s*-\s*$')        # 7,169.- -> 7,169.00
DOT_GROUPS = re.compile(r'^\s*(-?\d{1,3}(?:\.\d{3}){2,})\s*$')                    # 1.234.567 -> 1,234,567.00 (11.877 is ambiguous)


def dotted_thousands(rec, task, changes):
    """Money printed or read with the wrong marks: 1.003.66 and 1.234.567 (dots as thousands separators), 113,26699
    (lost decimal point), 7,169.- (dash for zero satang). A single dot group (11.877) could be 11.88 or 11,877: kept."""
    sep = '' if NO_COMMAS.search(task or '') else ','
    for path, node in _nodes(rec):
        for k, v in list(node.items()):
            if not (isinstance(v, str) and isinstance(k, str) and AMOUNT_KEY.search(k)) or RATE_KEY.search(k):
                continue
            if m := DOTTED.match(v):
                _set(node, path, k, m.group(1).replace('.', sep) + '.' + m.group(2), 'dots_as_thousands_separators', changes)
            elif m := LOST_POINT.match(v):
                _set(node, path, k, (m.group(1) + ',' + m.group(2)).replace(',', sep) + '.' + m.group(3), 'decimal_point_restored', changes)
            elif m := DASH_CENTS.match(v):
                _set(node, path, k, m.group(1).replace(',', sep) + '.00', 'dash_satang_as_zero', changes)
            elif m := DOT_GROUPS.match(v):
                _set(node, path, k, m.group(1).replace('.', sep) + '.00', 'dots_as_thousands_separators', changes)


TAXNO_FIELD = re.compile(r'^tax_?(no|invoice_?no)$', re.I)
DOCNO_FIELD = re.compile(r'^(doc|document|invoice|receipt)_?(no|number)$', re.I)
TOTAL_KEY = re.compile(r'^(total|grand_?total|total_?amount|net_?total)$', re.I)


def sanity(rec, changes):
    """Values that cannot be what the field means: a tax-invoice number that is a 13-digit tax ID (beside a document
    number), VAT equal to a non-zero total, a date with no day/month/year shape (e.g. "270")."""
    for path, node in _nodes(rec):
        keys = [k for k in node if isinstance(k, str)]
        if any(DOCNO_FIELD.search(k) for k in keys):
            for k in keys:
                if TAXNO_FIELD.search(k) and isinstance(node[k], str) and _tax_ok(node[k]) and len(re.sub(r'\D', '', node[k])) == len(node[k].replace(' ', '').replace('-', '')):
                    _set(node, path, k, None, 'tax_invoice_number_was_tax_id', changes)
        tk = next((k for k in keys if TAXAMT_KEY.search(k)), None)
        tot = next((k for k in keys if TOTAL_KEY.search(k)), None)
        if tk and tot and (a := _dec(node.get(tk))) is not None and a > 0 and a == _dec(node.get(tot)):
            _set(node, path, tk, None, 'vat_equal_to_total_cleared', changes)
        for k in keys:
            v = node[k]
            if DATE_KEY.search(k) and isinstance(v, str) and v.strip() and not DMY.match(v) and not YMD.match(v) \
                    and not re.search(r'\d{1,2}\s*[/.-]\s*\d{1,2}\s*[/.-]\s*\d{2,4}', v) and re.fullmatch(r'\s*\d{1,4}\s*', v):
                _set(node, path, k, None, 'not_a_date_cleared', changes)


LINE_QTY = re.compile(r'^(qty|quantity|จำนวน)$', re.I)
LINE_PRICE = re.compile(r'^(price|unit_?price|ราคา(ต่อหน่วย)?)$', re.I)
LINE_AMOUNT = re.compile(r'^(amount|line_?amount|จำนวนเงิน)$', re.I)
SUM_KEY = re.compile(r'^sum_?of_?item_?amount$|^subtotal$|^items?_?total$', re.I)
DOT3_QTY = re.compile(r'^\s*(\d{1,3})((?:\.\d{3})+)\s*$')
CENT = Decimal('0.01')


def _line_keys(lines):
    first = lines[0]
    get = lambda rx: next((k for k in first if isinstance(k, str) and rx.search(k)), None)
    return get(LINE_QTY), get(LINE_PRICE), get(LINE_AMOUNT)


def items_subtotal(rec):
    """The header's sum of item amounts (or before-tax amount when the task has no separate sum)."""
    h = _header(rec)
    if h is None:
        return None
    _, head = h
    k = next((k for k in head if isinstance(k, str) and SUM_KEY.search(k)), None) or next((k for k in head if isinstance(k, str) and BEFORE_KEY.search(k)), None)
    disc = next((k for k in head if isinstance(k, str) and re.search(r'^discount(_amount)?$', k, re.I)), None)
    if disc and (_dec(head.get(disc)) or 0) and not SUM_KEY.search(k or ''):
        return None  # before-tax is after a discount: not the plain sum of lines
    return _dec(head.get(k)) if k else None


def line_arithmetic(rec, changes):
    """Item rows checked with quantity x price = amount:
    - a quantity like 4.729 whose dots are thousands separators (4729 x 14.00 = 66,206.00) loses them, when the
      read value does not fit the amount and the dot-free one does;
    - one line amount that disagrees with quantity x price takes that product, when it makes the lines add up to
      the printed sum of items exactly (and they did not before). Its line before-tax amount follows."""
    for lk, lines in list(rec.items()) if isinstance(rec, dict) else []:
        if not (isinstance(lines, list) and lines and all(isinstance(x, dict) for x in lines)):
            continue
        qk, pk, ak = _line_keys(lines)
        if not (qk and pk and ak):
            continue
        for i, x in enumerate(lines):
            q, pr, am = x.get(qk), _dec(x.get(pk)), _dec(x.get(ak))
            if isinstance(q, str) and (m := DOT3_QTY.match(q)) and pr and am is not None:
                new = Decimal(m.group(1) + m.group(2).replace('.', ''))
                if abs(Decimal(q.strip()) * pr - am) > CENT and abs(new * pr - am) <= CENT:
                    _set(x, (lk, i), qk, str(new), 'quantity_dots_as_thousands_separators', changes)
        sub = items_subtotal(rec)
        if sub is None:
            continue
        amts = [_dec(x.get(ak)) for x in lines]
        if any(a is None for a in amts) or abs(sum(amts) - sub) <= CENT:
            continue
        bad = []
        for i, x in enumerate(lines):
            q, pr = _dec(x.get(qk)), _dec(x.get(pk))
            if q is not None and pr is not None and abs(q * pr - amts[i]) > CENT:
                bad.append((i, (q * pr).quantize(CENT, ROUND_HALF_UP)))
        if len(bad) != 1:
            continue
        i, fixed = bad[0]
        if abs(sum(amts) - amts[i] + fixed - sub) > CENT:
            continue
        x = lines[i]; old = x[ak]
        _set(x, (lk, i), ak, _fmt(old, fixed), 'line_amount_is_quantity_times_price', changes)
        bk = next((k for k in x if isinstance(k, str) and BEFORE_KEY.search(k)), None)
        if bk and _dec(x.get(bk)) == amts[i]:
            _set(x, (lk, i), bk, _fmt(x[bk], fixed), 'line_amount_is_quantity_times_price', changes)


TAXNO_RULE = re.compile(r'TaxNo\s*/\s*TaxDate\s*:?.{0,120}?=\s*DocNo\s*/\s*DocDate|TaxNo\s*=\s*DocNo|tax_no\s*=\s*doc_no', re.I | re.S)


def sync_tax_no(rec, task, changes):
    """The task says TaxNo/TaxDate = DocNo/DocDate (cash bills, tax invoices). When the record already carries that
    decision (tax date filled and equal to the document date) but the tax-invoice number is empty, it is the
    document number: an empty TaxNo next to a filled TaxDate is a lost value, not a credit sale."""
    if not TAXNO_RULE.search(task or ''):
        return
    for path, node in _nodes(rec):
        keys = [k for k in node if isinstance(k, str)]
        dk = next((k for k in keys if DOCNO_FIELD.search(k)), None)
        tk = next((k for k in keys if TAXNO_FIELD.search(k)), None)
        tdk = next((k for k in keys if re.fullmatch(r'tax_?date', k, re.I)), None)
        ddk = next((k for k in keys if DOC_DATE_KEY.search(k)), None)
        if not (dk and tk and tdk and ddk):
            continue
        doc, tax, td, dd = node.get(dk), node.get(tk), node.get(tdk), node.get(ddk)
        if isinstance(doc, str) and doc.strip() and not (isinstance(tax, str) and tax.strip()) \
                and isinstance(td, str) and td.strip() and td == dd:
            _set(node, path, tk, doc, 'tax_invoice_number_is_document_number_by_task', changes)


WH_KEY = re.compile(r'^(wh|warehouse)_?code$', re.I)
SHELF_KEY = re.compile(r'^shelf_?code$', re.I)
WH_RULE = re.compile(r'((?:WHCode|ShelfCode)(?:\s*=\s*(?:WHCode|ShelfCode))*)\s*=\s*["“]([^"”\n]{1,60})["”]', re.I)


def fixed_warehouse(rec, task, changes):
    """The task fixes the warehouse and shelf of every item line (WHCode = ShelfCode = "000/สำนักงานใหญ่"): an empty
    wh_code / shelf_code on an item row takes that text. A value the VLM did read is kept."""
    want = {}
    for m in WH_RULE.finditer(task or ''):
        names = {n.lower() for n in re.findall(r'WHCode|ShelfCode', m.group(1), re.I)}
        for n in names:
            want['wh' if n == 'whcode' else 'shelf'] = m.group(2).strip()
    if not want:
        return
    for path, node in _nodes(rec):
        if not any(isinstance(i, int) for i in path):
            continue
        for k in [k for k in node if isinstance(k, str)]:
            kind = 'wh' if WH_KEY.search(k) else 'shelf' if SHELF_KEY.search(k) else None
            if kind in want and not (node.get(k) or '').strip():
                _set(node, path, k, want[kind], 'item_warehouse_fixed_by_task', changes)


def enforce(rec, task, hidden_item=None):
    """Apply the task's own formulas and formats to one page result in place; return the change notes."""
    changes = []
    if not isinstance(rec, dict):
        return changes
    fill_item_names(rec, hidden_item, changes)
    if os.getenv('V2_ENFORCE', '1') == '0':
        return changes
    if os.getenv('V2_TASK_SPELLING', '1') != '0':
        task_spelling(rec, task, changes)
    debtor(rec, task, changes)
    fixed_warehouse(rec, task, changes)
    dotted_thousands(rec, task, changes)
    sanity(rec, changes)
    if os.getenv('V2_LINE_ARITHMETIC', '1') != '0':
        line_arithmetic(rec, changes)
    if os.getenv('V2_SYNC_TAXNO', '1') != '0':
        sync_tax_no(rec, task, changes)
    plain_numbers(rec, changes)
    if NO_COMMAS.search(task or ''):
        strip_commas(rec, changes)
    if GREGORIAN.search(task or '') and not re.search(r'ไม่(ต้อง)?แปลง|do\s+not\s+convert|ให้แอป\S{0,4}แปลงปี', task or '', re.I) and os.getenv('V2_ENFORCE_GREGORIAN', '1') != '0':
        gregorian(rec, changes)
    due_dates(rec, changes)
    line_vat(rec, changes)
    if os.getenv('V2_THAI_FIX', '1') != '0':
        thai_spelling(rec, changes)
    return changes


ADDRESS_KEY = re.compile(r'addr|ที่อยู่', re.I)


def thai_spelling(rec, changes):
    """Misread business words (บรีษัท, ใบกากับภาษี) and place names in addresses (แขวงแสนดา 10150 -> แสมดำ),
    checked against the Thai word list and the address list (app.v2_thai). Real words are never changed."""
    from .v2_thai import fix_text
    for path, node in _nodes(rec):
        for k, v in list(node.items()):
            if not isinstance(v, str) or not re.search(r'[\u0E01-\u0E4E]', v):
                continue
            new, fixes = fix_text(v, address=bool(ADDRESS_KEY.search(str(k))))
            if fixes and new != v:
                _set(node, path, k, new, 'thai_spelling', changes)
