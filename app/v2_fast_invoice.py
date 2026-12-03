"""Deterministic metadata for positively recognized numbered bilingual invoices."""
import html
import re
from decimal import Decimal, ROUND_HALF_UP

from .v2_bilingual import build
from .v2_item_evidence import _Rows


_FIELDS = {
    '': 'document_type copy_status document_number issue_date payment_terms po_number remarks',
    'seller': 'name_th name_en address_th address_en phone tax_id branch',
    'customer': 'name address tax_id',
    'payment': 'methods_checked bank branch cheque_no cheque_date',
    'summary': 'total_amount discount after_discount vat_rate_percent vat_amount grand_total amount_in_words',
    'signatures': 'received_by received_date delivered_by delivered_date approved_by collector_cashier collector_date',
}


def _project(props, values):
    missing = {}

    def project(fields, group=''):
        record = {}
        for key, sub in fields.items():
            if not group and key == 'items':  # Caller owns the recovered item table.
                continue
            if not group and key and key in _FIELDS and sub.get('type') == 'object':
                record[key] = project(sub['properties'], key)
                continue
            if key not in _FIELDS[group].split():
                raise ValueError
            path = f'{group}.{key}' if group else key
            kind = 'number' if group == 'summary' and key != 'amount_in_words' else 'string'
            expected = {'anyOf': [{'type': kind}, {'type': 'null'}]}
            if path == 'payment.methods_checked':
                expected = {'type': 'array', 'items': {'type': 'string'}}
            if sub != expected:
                raise ValueError
            v = values.get(path)
            if v is None:
                missing[path] = 'footer' if group in ('payment', 'summary', 'signatures') or key == 'remarks' else 'header'
                v = [] if path == 'payment.methods_checked' else None
            record[key] = v
        return record

    try:
        return project(props), missing
    except (KeyError, ValueError):
        return None


def _summary(text, doc, words, height):
    # The supported form prints its summary below the item table. Do not match a
    # product description or take the first of several conflicting summaries.
    footer = html.unescape(re.sub(r'<[^>]+>', ' ', re.split(r'</table\s*>', text, flags=re.I)[-1]))
    money = r'((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\.[0-9]{2})(?=\s|$)'

    def read(label):
        matches = re.findall(r'\b' + label + r'\s*[:：]?\s*' + money, footer, re.I)
        if len(matches) == 1:
            return Decimal(matches[0].replace(',', ''))

    vat_label = r'VAT\s+[0-9]+(?:\.[0-9]+)?\s*%'
    net, vat, grand = read('AFTER DISCOUNT'), read(vat_label), read('GRAND TOTAL')
    if net is None or vat is None or grand is None:
        return None
    if (net, vat, grand) != tuple(Decimal(str(v)) for v in (doc.subtotal_net, doc.vat_amount, doc.total_amount)):
        return None
    gross, discount = read('TOTAL AMOUNT'), read(r'(?<!AFTER )DISCOUNT')
    rates = re.findall(r'\bVAT\s+([0-9]{1,3}(?:\.[0-9]{1,4})?)\s*%', footer, re.I)
    values = {'summary.after_discount': float(net), 'summary.vat_amount': float(vat), 'summary.grand_total': float(grand)}
    if gross is not None and discount is not None and gross-discount == net:
        values.update({'summary.total_amount': float(gross), 'summary.discount': float(discount)})
    if len(rates) == 1 and (net*Decimal(rates[0])/100).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) == vat:
        values['summary.vat_rate_percent'] = float(rates[0])
    phrase = _row_value(footer.splitlines(), r'\s*(?:Amount in words|จำนวนเงินตัวอักษร)\s*[:：]\s*([A-Za-zก-๙][A-Za-zก-๙ -]{2,180})\s*')
    if phrase:
        lower = ' '.join(w[4] for w in words if w[1] >= height * .65)
        if re.search(r'(?<!\S)' + re.escape(phrase) + r'(?!\S)', lower, re.I):
            values['summary.amount_in_words'] = phrase
    return values


def _row_value(rows, pattern):
    found = [m[1].strip() for row in rows if (m := re.fullmatch(pattern, row, re.I))]
    return found[0] if len(found) == 1 else None


def _header(text, words, doc):
    parser = _Rows()
    parser.feed(text)
    rows = []
    for row in filter(None, parser.rows):
        line = ' '.join(' '.join(row[0]).split())
        if 'DESCRIPTION' in line.upper() and 'QUANTITY' in line.upper():
            break
        rows.append(line)
    sold = next((i for i, s in enumerate(rows) if 'SOLD TO' in s.upper()), 0)
    seller_rows = rows[:sold]
    buyer_id = _row_value(rows[sold:], r'เลขประจำตัวผู้เสียภาษีอากร\s+([0-9 ]{13,23})')
    values = {
        'document_number': _row_value(rows, r'เลขที่\s+([A-Z0-9][A-Z0-9/-]{0,59})\s+NO\.'),
        'issue_date': _row_value(rows, r'วันที่\s+DATE\s+([0-9]{2}/[0-9]{2}/[0-9]{4})'),
        'po_number': _row_value(rows, r'(?:เลขที่ใบสั่งซื้อ\s+)?P/O NO\.\s+([A-Z0-9][A-Z0-9/-]{0,59})'),
        'payment_terms': _row_value(rows, r'(?:เงื่อนไขการชำระเงิน\s+)?TERMS OF PAYMENT\s+([\w][\w /-]{0,49})'),
        'seller.phone': _row_value(seller_rows, r'(?:โทร\./)?TEL\s*:?\s*([0-9][0-9 -]{5,18}[0-9])'),
        'seller.tax_id': doc.seller.tax_id,
        'customer.tax_id': doc.buyer.tax_id if buyer_id and buyer_id.replace(' ', '') == doc.buyer.tax_id else None,
    }
    table_y = min((w[1] for w in words if w[4].upper() in ('DESCRIPTION','QUANTITY')), default=0)
    buyer_y = min((w[1] for w in words if 'ผู้ซื้อ' in w[4] or w[4].upper()=='SOLD'), default=0)
    issuer = ' '.join(w[4] for w in words if w[1] < min(table_y,buyer_y))
    buyer = ' '.join(w[4] for w in words if buyer_y <= w[1] < table_y)
    if re.search(r'\bTAX\s+INVOICE\b',issuer,re.I):
        values['document_type'] = 'TAX INVOICE'
    statuses = set(re.findall(r'(?<![A-Z])(?:COPY|ORIGINAL)(?![A-Z])', issuer.upper()))
    if len(statuses) == 1:
        values['copy_status'] = statuses.pop()
    th = _row_value(seller_rows, r'สำนักงานใหญ่\s*:\s*(.{1,200}?)\s+Head Office\s*:.*')
    en = _row_value(seller_rows, r'.*\bHead Office\s*:\s*(.{1,200})')
    branch = _row_value(seller_rows, r'(?:[^:]{1,60}/)?Branch\s*:\s*([0-9]{5}|สำนักงานใหญ่|Head Office)')
    address = _row_value(rows[sold:], r'ที่อยู่\s+ADDRESS\s+(.{1,200})')
    for key, candidate, zone in [('seller.name_en',doc.seller.name,issuer), ('customer.name',doc.buyer.name,buyer),
                                 ('seller.address_th',th,issuer), ('seller.address_en',en,issuer),
                                 ('seller.branch',branch,issuer), ('customer.address',address,buyer)]:
        if candidate and re.search(r'(?<!\S)' + re.escape(candidate) + r'(?!\S)', zone, re.I):
            values[key] = candidate
    return values


def fast_invoice(props, text, spatial):
    """Return (requested metadata, dotted missing path -> zone), or None to fall back.

    Prefer passing only metadata properties after item_cells succeeds. If the
    caller passes the full shape, verify the item contract but do not emit rows.
    Unresolved string arrays are empty placeholders, not evidence of a blank box.
    """
    if not spatial or len(spatial) != 3:
        return None
    if 'items' in props:
        from .v2_shaped_extract import item_cells
        if item_cells(text, props['items']) is None:
            return None
    words, _, height = spatial
    result = build(text, words)
    if result is None:
        return None
    doc, _ = result
    values = _summary(text, doc, words, height)
    if values is None:
        return None
    values.update(_header(text, words, doc))
    return _project(props, values)
