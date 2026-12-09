"""Deterministic consistency checks on a structured invoice/receipt record (one page).

Only acts on well-known field names, so arbitrary user schemas pass through untouched.
A value is corrected only when it can be derived from other printed numbers on the same
page; a value that contradicts the rest and cannot be derived is set to null (reviewable)
instead of being guessed. Every change is reported.
"""
import math
import os
import re

FUEL = re.compile(r'diesel|gasohol|benzin|e20|e85|ดีเซล|เบนซิน|แก๊สโซฮอล|โซฮอล์|น้ำมัน', re.I)
DOC_KEYS = ('document_number', 'invoice_no', 'invoice_number', 'receipt_no', 'doc_no', 'tax_invoice_no')
NOT_A_DOC_NO = re.compile(r'บริษัท|จำกัด|ห้างหุ้นส่วน|สาขา|สำนักงาน|ถนน|แขวง|เขต')


def _num(v):
    return type(v) in (int, float) and math.isfinite(v)


def _close(a, b, tol=0.02):
    return _num(a) and _num(b) and abs(a - b) <= tol


def _digits(s):
    return re.sub(r'\D', '', s) if isinstance(s, str) else ''


def valid_tax_id(s):
    """Thai 13-digit tax id with a valid check digit (mod-11)."""
    d = _digits(s)
    if len(d) != 13:
        return False
    total = sum(int(d[i]) * (13 - i) for i in range(12))
    return (11 - total % 11) % 10 == int(d[12])


def _decimals(v):
    s = repr(float(v))
    return len(s.split('.')[1].rstrip('0')) if '.' in s else 0


def _holder(record, key):
    """Return (dict, key) for summary-style fields, nested under 'summary' or at the top level."""
    s = record.get('summary')
    if isinstance(s, dict) and key in s:
        return s, key
    return (record, key) if key in record else (None, None)


def _tax(record, side):
    party = record.get(side)
    if isinstance(party, dict) and 'tax_id' in party:
        return party, 'tax_id'
    k = side + '_tax_id'
    return (record, k) if k in record else (None, None)


def check(record):
    """Fix one page in place; return a list of change notes."""
    if not isinstance(record, dict):
        return []
    notes = []

    def set_(d, k, v, why):
        if d is not None and d.get(k) != v:
            notes.append({'field': k, 'from': d.get(k), 'to': v, 'reason': why})
            d[k] = v

    # 0. A tax id whose check digit fails is certainly misread.
    sd, sk = _tax(record, 'seller')
    bd, bk = _tax(record, 'buyer')
    for d_, k_ in ((sd, sk), (bd, bk)):
        if d_ is not None and isinstance(d_.get(k_), str) and d_.get(k_).strip() and not valid_tax_id(d_.get(k_)):
            set_(d_, k_, None, 'tax_id_check_digit_invalid')
    # 1. Buyer tax id copied from the seller.
    seller_id, buyer_id = (_digits(sd.get(sk)) if sd else ''), (_digits(bd.get(bk)) if bd else '')
    if bd and buyer_id and buyer_id == seller_id:
        # One of the two was copied from the other, but which one cannot be derived from the page.
        mode = os.getenv('V2_POSTCHECK_SAME_TAX', 'flag')
        if mode == 'null_both':
            set_(bd, bk, None, 'buyer_and_seller_tax_id_identical')
            set_(sd, sk, None, 'buyer_and_seller_tax_id_identical')
            buyer_id = seller_id = ''
        elif mode == 'null_buyer':
            set_(bd, bk, None, 'buyer_tax_id_equals_seller')
            buyer_id = ''
        else:
            notes.append({'field': 'tax_id', 'from': bd.get(bk), 'to': bd.get(bk), 'reason': 'buyer_and_seller_tax_id_identical_review'})

    # 2. Document number that is really a tax id or a name/address fragment.
    for k in DOC_KEYS:
        v = record.get(k)
        if isinstance(v, str) and v.strip():
            d = _digits(v)
            if (len(d) == 13 and d in (seller_id, buyer_id)) or (len(d) == 13 and d == v.strip()) or NOT_A_DOC_NO.search(v):
                set_(record, k, None, 'document_number_is_not_a_document_number')

    # 3. Item rows: quantity x unit_price must match the printed amount.
    items = record.get('items')
    amounts = []
    if isinstance(items, list):
        for row in items:
            if not isinstance(row, dict):
                continue
            q, u, a = row.get('quantity'), row.get('unit_price'), row.get('amount')
            if _num(a):
                amounts.append(a)
            if not (_num(q) and _num(u) and _num(a)) or a == 0:
                continue
            gross_row = q * u
            if abs(gross_row - a) > max(1.0, abs(a) * 0.01):
                pct = (1 - a / gross_row) * 100 if gross_row else None
                if pct is not None and 0 < pct <= 50 and abs(pct - round(pct)) < 0.05:
                    continue  # a whole-percent line discount (e.g. 10%): the printed values are consistent
                if abs(q * u / 1000 - a) <= max(0.01, abs(a) * 0.001):
                    # "2.500" read as 2500: a thousands-separator misread of the unit price
                    set_(row, 'unit_price', round(u / 1000, 6), 'unit_price_thousand_separator_misread')
                    continue
                set_(row, 'quantity', None, 'quantity_x_unit_price_does_not_match_amount')
                set_(row, 'unit_price', None, 'quantity_x_unit_price_does_not_match_amount')
            elif FUEL.search(str(row.get('description') or '')) and _decimals(u) == 3 and _decimals(q) <= 2:
                # Fuel receipts print litres with 3 decimals and price per litre with 2: swapped.
                row['quantity'], row['unit_price'] = u, q
                notes.append({'field': 'quantity/unit_price', 'from': [q, u], 'to': [u, q], 'reason': 'fuel_litres_and_price_swapped'})

    # 4a. Statements: an amount in the withdrawal column when the balance went up (or the reverse) is in the
    #     wrong column. Moved only when the balance chain holds after the move and not before.
    for key, rows in list(record.items()):
        if isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows):
            notes.extend(_statement_direction(record, key, rows))

    # 4. Totals: derive the grand total from printed amounts when VAT shows which kind of document it is.
    gd, gk = _holder(record, 'grand_total')
    vd, vk = _holder(record, 'vat_amount')
    td, tk = _holder(record, 'total_amount')
    dd, dk = _holder(record, 'discount')
    vat = vd.get(vk) if vd else None
    grand = gd.get(gk) if gd else None
    total = td.get(tk) if td else None
    disc = (dd.get(dk) if dd else 0) or 0
    gross = round(sum(amounts), 2) if amounts else None
    if gd is not None and _num(vat) and vat > 0:
        if _num(gross) and _close(vat, round(gross * 7 / 107, 2), 0.02):
            # VAT-inclusive receipt: the rows add up to the amount paid.
            if not _close(grand, gross, 0.01):
                set_(gd, gk, gross, 'vat_inclusive_rows_equal_grand_total')
            if td is not None and _num(total) and not _close(total, round(gross - vat, 2), 0.01) and not _close(total, gross, 0.01):
                set_(td, tk, round(gross - vat, 2), 'vat_inclusive_pre_tax_total')
        elif _num(total) and _num(disc) and _close(vat, round((total - disc) * 0.07, 2), 0.02):
            # VAT-exclusive invoice: grand total = net + VAT (not the amount after withholding tax).
            want = round(total - disc + vat, 2)
            if not _close(grand, want, 0.01):
                set_(gd, gk, want, 'vat_exclusive_grand_total')
    return notes


BALANCE_KEY = re.compile(r'balance|คงเหลือ', re.I)
DEBIT_KEY = re.compile(r'withdraw|debit|ถอน|ลูกหนี้|paid_?out', re.I)
CREDIT_KEY = re.compile(r'deposit|credit|ฝาก|เจ้าหนี้|paid_?in', re.I)
OPENING_KEY = re.compile(r'opening|brought|ยอดยกมา|beginning', re.I)


def _statement_direction(record, key, rows):
    bal = next((k for k in rows[0] if BALANCE_KEY.search(k)), None)
    deb = next((k for k in rows[0] if DEBIT_KEY.search(k)), None)
    cre = next((k for k in rows[0] if CREDIT_KEY.search(k)), None)
    if not (bal and deb and cre) or deb == cre:
        return []
    opening = next((v for k, v in record.items() if OPENING_KEY.search(k) and _num(v)), None)
    notes, prev = [], opening
    for i, r in enumerate(rows):
        b, d, c = r.get(bal), r.get(deb), r.get(cre)
        if _num(prev) and _num(b):
            d0 = d if _num(d) else 0
            c0 = c if _num(c) else 0
            if (_num(d) and d) != (_num(c) and c) and not _close(prev - d0 + c0, b, 0.011) and _close(prev - c0 + d0, b, 0.011):
                r[deb], r[cre] = c, d
                notes.append({'field': f'{key}[{i}].{deb}/{cre}', 'from': [d, c], 'to': [c, d], 'reason': 'transaction_direction_from_balance'})
        prev = b if _num(b) else None
    return notes
