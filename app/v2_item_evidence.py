"""Page-local, deterministic item evidence from Typhoon OCR, without model I/O."""
from dataclasses import dataclass, field
from decimal import Decimal
from html.parser import HTMLParser
import re
import unicodedata


@dataclass
class ItemEvidence:
    line: dict
    headers: tuple[str, ...]
    cells: tuple[str, ...]
    warnings: list[str] = field(default_factory=list)
    sources: list[tuple[tuple[str, ...], tuple[str, ...]]] = field(default_factory=list)

    def __post_init__(self):
        self.sources.append((self.headers, self.cells))


_NON_ITEM = re.compile(
    r'(?:sub\s*total|grand\s*total|total\b|net amount|amount (?:due|paid)|balance|'
    r'discount|withholding|payment|paid by|change due|tax(?:\s|$)|vat\b|cash(?:\s|$)|'
    r'premium\b|stamp duty|insured (?:amount|vehicle)|insurance premium|policy no|'
    r'รวม|ยอดรวม|ยอดชำระ|ยอดสุทธิ|ภาษี|หักภาษี|ส่วนลด|ชำระ|เงินทอน|จำนวนเงินรวม|'
    r'มูลค่า(?:ก่อน|ภาษี|สินค้า)|เบี้ยประกัน|อากรแสตมป์|ทุนประกัน|อุปกรณ์เพิ่มพิเศษ|กรมธรรม์)', re.I)


class _Rows(HTMLParser):
    """Only completed physical rows; table boundaries invalidate header state."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self.cells = self.text = None
        self.spans = []

    def _cell(self):
        if self.text is not None and self.cells is not None:
            self.cells.append(''.join(self.text).strip())
            self.text = None

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.rows.append(None)
            self.cells = self.text = None
        elif tag == 'tr':
            self.cells, self.spans, self.text = [], [], None
        elif tag in ('td', 'th') and self.cells is not None:
            self._cell()
            attr = dict(attrs)
            self.spans.append(attr.get('colspan', '1') if attr.get('rowspan', '1') == '1' else 'rowspan')
            self.text = []
        elif tag == 'br' and self.text is not None:
            self.text.append('\n')

    def handle_endtag(self, tag):
        if tag in ('td', 'th'):
            self._cell()
        elif tag == 'tr' and self.cells is not None:
            self._cell()
            self.rows.append((tuple(self.cells), tuple(self.spans)))
            self.cells = None
        elif tag == 'table':
            self.rows.append(None)
            self.cells = self.text = None

    def handle_data(self, data):
        if self.text is not None:
            self.text.append(data)


_LABELS = {
    'description': ('# รายละเอียด', 'รายละเอียด', 'รายการ', 'รายการสินค้า', 'description', 'item description'),
    'quantity': ('จำนวน', 'quantity', 'qty', 'qty.'),
    'unit_price': ('ราคาต่อหน่วย', 'ราคาขายปลีกต่อหน่วย', 'ราคารายปลีกต่อหน่วย', 'unit price', 'price/unit'),
    'amount': ('ราคารวมเงิน', 'ยอดรวม', 'จำนวนเงิน', 'amount', 'line total'),
}


def _key(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


_ROLES = {_key(label): role for role, labels in _LABELS.items() for label in labels}
_NUMBER = r'(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?'


def _number(token):
    if len(token) <= 24 and re.fullmatch(_NUMBER, token):
        value = Decimal(token.replace(',', ''))
        if value <= 10**13:
            return value
    return None


def _line(desc, quantity, price, amount):
    return dict(description=desc, quantity=quantity, unit_price=price, amount=amount,
                vat_basis='unknown', vat_rate=None, printed_line_vat=None)


_FUEL = re.compile(r'(?:diesel|gasohol|gasoline|petrol|ดีเซล|เบนซิน|แก๊สโซฮอล์)', re.I)
_CENT = Decimal('0.01')


_INLINE = re.compile(
    rf'(?P<name>[^\d,;:/]{{2,60}}?)\s+(?P<q>{_NUMBER})\s*(?:L|ลิตร)\s*[,;]?\s*'
    rf'(?P<p>{_NUMBER})\s*(?:B|฿|บาท)?\s*/\s*(?:L|ลิตร)\s+(?P<a>{_NUMBER})', re.I)


def _inline(cells):
    match = _INLINE.fullmatch(' '.join(cells).strip())
    if match and _FUEL.search(match['name']):
        price, amount = _number(match['p']), _number(match['a'])
        qty = _fuel_volume(match['q'], price, amount)
        return ItemEvidence(_line(match['name'].strip(), qty, price, amount), (), cells)
    return None


def _merged_slip_cell(original):
    if len(original) != 1:
        return None
    parts = [s.strip() for s in original[0].splitlines() if s.strip()]
    # The next physical line must be solely the item amount, never a later
    # labeled summary. Keep the damaged volume/price verbatim in evidence.
    if len(parts) < 2 or (len(parts) > 2 and not _NON_ITEM.match(parts[2])):
        return None
    amount = _number(parts[1])
    name = re.fullmatch(r'([^0-9,:/]{2,60}?)\s+[0-9][0-9.,/% ]{1,15}L\s*[,;]\s*[0-9][0-9.,/% ]{1,15}(?:B|฿)?/L', parts[0], re.I)
    if amount is not None and name and _FUEL.search(name[1]) and not _NON_ITEM.match(name[1]):
        inline = _inline(tuple(parts[:2]))
        return inline or ItemEvidence(_line(name[1], None, None, amount), (), tuple(parts[:2]), ['fuel_units_unreadable'])
    return None


def _fuel_volume(token, price, amount):
    # In a proven litre position only, disambiguate one comma with three
    # fractional digits by product. Do not do this in currency/ID columns.
    value = _number(token)
    if price is not None and amount is not None and re.fullmatch(r'[0-9]{1,3},[0-9]{3}', token):
        alt = Decimal(token.replace(',', '.'))
        tolerance = _fuel_tolerance(alt, price)
        if abs(alt * price - amount) <= tolerance < abs(value * price - amount):
            return alt
    return value


def _fuel_tolerance(q, p):
    volume_rounding = min(p * Decimal('.0005'), Decimal('.025')) if q.as_tuple().exponent == -3 else 0
    return _CENT / 2 + volume_rounding


def _check_rows(rows, subtotal_net, vat_amount, total_amount, rates, candidates):
    net, vat, total = (Decimal(str(v)) if v is not None else None for v in (subtotal_net, vat_amount, total_amount))
    balanced = net is not None and vat is not None and total is not None and abs(net + vat - total) <= _CENT
    for row in rows:
        line = row.line
        q, p, a = (line[k] for k in ('quantity', 'unit_price', 'amount'))
        if None in (q, p, a):
            continue
        # Dispensed litres are displayed to 3 decimals. Only allow that half-tick
        # of volume plus half a cent of money rounding; never tolerate whole baht.
        tolerance = _CENT / 2
        if _FUEL.search(line['description']):
            tolerance = _fuel_tolerance(q, p)
        if abs(q * p - a) > tolerance:
            row.warnings.append('row_arithmetic_conflict')
            line['unit_price'] = line['quantity'] = None
            if not (balanced and len(rows) == 1 and a in (net, total)):
                line['amount'] = None

    _reader_conflicts(rows, candidates)
    if not balanced or not rows or any(r.line['amount'] is None for r in rows):
        return
    summed = sum(r.line['amount'] for r in rows)
    is_net, is_gross = abs(summed - net) <= _CENT, abs(summed - total) <= _CENT
    for row in rows:
        if not (is_net or is_gross):
            row.line['amount'] = None
            row.warnings.append('item_document_total_conflict')
        elif is_net != is_gross:
            row.line['vat_basis'] = 'exclusive' if is_net else 'inclusive'
            if len(rows) == len(rates) == 1:
                rate, = rates
                if 0 <= rate <= 100 and abs(net * rate / 100 - vat) <= _CENT:
                    row.line['vat_rate'] = rate


def _name_key(text):
    # A model may quote the inline units as part of the name. Remove the
    # suffix only for matching; never use its numbers as printed cells.
    text = re.split(r'\s+(?=[0-9]+[.,][0-9]+\s*(?:L|ลิตร)\b)', text or '', maxsplit=1, flags=re.I)[0]
    return _key(text).replace('i\u0307', 'i')


def _merge_tables(groups, candidates):
    """A second table can be a tighter OCR pass on an already printed row."""
    confirmed = {_name_key(c.get('description')) for c in candidates}
    merged = []
    for group in groups:
        previous = list(merged)
        for row in group:
            key = _name_key(row.line['description'])
            matches = [x for x in previous if _name_key(x.line['description']) == key]
            if not matches and len(previous) == len(group) == len(candidates) == 1:
                # Only coalesce a description-only service row if the independent
                # candidate concurs with it and the second transcription differs
                # by just one Thai letter. Never fuzz-match quantities or dates.
                first = previous[0]
                prior = _name_key(first.line['description'])
                if (first.line['amount'] is None and prior in confirmed and len(prior) == len(key) >= 20
                        and re.findall(r'\d+', prior) == re.findall(r'\d+', key)):
                    differences = [(a, b) for a, b in zip(prior, key) if a != b]
                    numeric_agreement = all(row.line[f] is not None and candidates[0].get(f) is not None and row.line[f] == Decimal(str(candidates[0][f])) for f in ('quantity','unit_price','amount'))
                    if 0 < len(differences) <= (2 if numeric_agreement else 1) and all('ก' <= c <= 'ฮ' for pair in differences for c in pair):
                        matches = [first]
            if not matches and len(previous) == len(group) == len(candidates) == 1:
                # Conflicting product identities are not a second invoice line.
                target = previous[0]
                target.sources.extend(row.sources)
                target.line.update(quantity=None, unit_price=None, amount=None)
                target.warnings.append('crop_identity_conflict')
                continue
            if not matches:
                merged.append(row)
                continue
            if len(matches) != 1 or sum(_name_key(x.line['description']) == key for x in group) != 1:
                for match in matches:
                    for f in ('quantity', 'unit_price', 'amount'):
                        match.line[f] = None
                    if 'crop_row_ambiguous' not in match.warnings:
                        match.warnings.append('crop_row_ambiguous')
                continue
            target = matches[0]
            target.sources.extend(row.sources)
            for f in ('quantity', 'unit_price', 'amount'):
                old, new = target.line[f], row.line[f]
                conflict = f + ':crop_conflict'
                if conflict in target.warnings or new is None:
                    continue
                if old is not None and old != new:
                    target.line[f] = None
                    target.warnings.append(conflict)
                elif old is None:
                    target.line[f] = new
    return merged


def _reader_conflicts(rows, candidates):
    for row in rows:
        key = _name_key(row.line['description'])
        matches = [c for c in candidates if _name_key(c.get('description')) == key]
        if not matches and len(rows) == len(candidates) == 1:
            matches = candidates
        for field in ('quantity', 'unit_price', 'amount'):
            observed = row.line[field]
            if observed is not None and any(c.get(field) is not None and Decimal(str(c[field])) != observed for c in matches):
                row.line[field] = None
                row.warnings.append(field + ':reader_conflict')


def _header(cells, spans):
    def role(cell):
        if direct:=_ROLES.get(_key(cell)):return direct
        pair=re.fullmatch(r'([ก-๙ ]+)\s+([a-zA-Z .]+)',cell)
        if pair and _ROLES.get(_key(pair[1]))==_ROLES.get(_key(pair[2])):return _ROLES.get(_key(pair[1]))
        return None
    roles = tuple(role(c) for c in cells)
    if (len(cells) == 3 and roles[1:] == ('quantity', 'amount')
            and re.fullmatch(r'ราคา.{0,8}ปลีก(?:ต่อ.{1,6}|.{1,8})', cells[0])):
        roles = ('unit_price', *roles[1:])
    if roles == ('unit_price', 'quantity', 'amount') and spans in (('2', '1', '1'), ('1', '1', '1')):
        # Pump slip: the retail-price heading spans the name and price columns.
        return (cells, ('description', *roles))
    if 'description' in roles and 'amount' in roles:
        return (cells, roles) if set(spans) == {'1'} and all(roles.count(r) <= 1 for r in _LABELS) else ()
    return None


def _typed_row(header, cells, spans):
    if (len(cells) == 1 and spans == (str(len(header[1])),)
            and len(header[1]) >= 4 and header[1][-4] == 'description' and set(header[1][-3:]) == {'unit_price', 'quantity', 'amount'}
            and (len(header[1]) == 4 or header[0][:-4] == ('รหัสสินค้า',))):
        tokens = cells[0].rsplit(None, 3)
        if len(tokens) == 4 and _FUEL.search(tokens[0]) and all(_number(t) is not None for t in tokens[1:]):
            fields = dict(zip(header[1][-4:], tokens))
            price, amount = _number(fields['unit_price']), _number(fields['amount'])
            return ItemEvidence(_line(tokens[0], _fuel_volume(fields['quantity'], price, amount), price, amount), header[0], cells)
    if (_key(header[0][0]).startswith('#') and len(cells) == 1
            and spans == (str(len(header[1])),)):
        numbered = re.fullmatch(r'[0-9]+\s+(.+)', cells[0])
        if numbered and not _NON_ITEM.match(numbered[1]) and any(c.isalpha() for c in numbered[1]):
            return ItemEvidence(_line(numbered[1], None, None, None), header[0], cells)
        return None
    if set(spans) != {'1'}:
        return None
    source = cells
    if len(header[0]) == 3 and len(header[1]) == 4 and len(cells) == 3 and _FUEL.search(cells[0]):
        cells = (*cells[:2], *cells[2].split())
    if len(cells) != len(header[1]):
        return None
    fields = dict(zip(header[1], cells))
    desc = fields['description']
    if not desc or not any(c.isalpha() for c in desc):
        return None
    if len(header[0]) != len(header[1]) and not _FUEL.search(desc):
        return None
    if header[1] == ('description', 'unit_price', 'quantity', 'amount') and _FUEL.search(desc):
        if not fields['unit_price'] and len(fields['amount'].split()) == 2:
            # Some pump rows are shifted by one empty cell, with the last
            # TWO tokens in the trailing TD. Consume the exact header order.
            fields['unit_price'] = fields['quantity']
            fields['quantity'], fields['amount'] = fields['amount'].split()
        price, amount = _number(fields['unit_price']), _number(fields['amount'])
        row = _line(desc, _fuel_volume(fields['quantity'], price, amount), price, amount)
    else:
        qty=re.sub(r'\s+(?:ชิ้น|ชุด|กล่อง|pcs?\.?)$', '',fields.get('quantity',''), flags=re.I)
        row = _line(desc, _number(qty), _number(fields.get('unit_price','')), _number(fields.get('amount','')))
        if fields.get('amount')=='แถม' and fields.get('unit_price')=='แถม':return ItemEvidence(row,header[0],source,['printed_free_item'])
    return ItemEvidence(row, header[0], source)


def recover_item_evidence(transcript, candidates=(), *, subtotal_net=None, vat_amount=None, total_amount=None):
    """Return only evidenced rows, in source order (empty for unpriced tables).

    Pass this page's raw HTML and optionally a second same-page crop table
    appended to it. candidates may be invoice_v2.Line objects or their dumps;
    they can veto a cell, never supply one. Pass only validated document totals.
    ItemEvidence.sources contains (headers, cells) for each contributing row.
    Line.model_validate(row.line) converts Decimal to the API numeric type.
    """
    if (re.search(r'กรมธรรม์(?:ประกันภัย)?(?:เลขที่)?|policy\s+(?:no\.?|number)\b', transcript, re.I)
            and re.search(r'ผู้เอาประกันภัย|ทุนประกัน|เบี้ยประกัน|sum insured|policyholder|insurance premium', transcript, re.I)):
        return []
    parser = _Rows()
    parser.feed(transcript)
    parser.close()
    groups = [[]]
    rows = groups[-1]
    header = None
    rates = set()
    for entry in parser.rows:
        if entry is None:
            if rows:
                rows = []
                groups.append(rows)
            header = None
            continue
        original, spans = entry
        cells = tuple(' '.join(c.split()) for c in original)
        for i, cell in enumerate(cells):
            if cell.casefold() in ('vat', 'ภาษีมูลค่าเพิ่ม') and i + 1 < len(cells):
                cell += ' ' + cells[i + 1]
            rate = re.match(r'^(?:VAT|ภาษีมูลค่าเพิ่ม)\s*[:(]?\s*([0-9]{1,3}(?:\.[0-9]{1,3})?)\s*%', cell, re.I)
            if rate:
                rates.add(Decimal(rate[1]))
        if 'rowspan' in spans:
            header = None
            continue
        recognized = _header(cells, spans)
        if recognized is not None:
            header = recognized or None
            continue
        if any(_NON_ITEM.match(c.strip()) for c in cells):
            header = None
            continue
        inline = _inline(cells) or _merged_slip_cell(original)
        if inline is not None:
            rows.append(inline)
            continue
        if header:
            typed = _typed_row(header, cells, spans)
            if typed:
                rows.append(typed)
    candidates = [c.model_dump() if hasattr(c, 'model_dump') else c for c in candidates]
    rows = _merge_tables(groups, candidates)
    _check_rows(rows, subtotal_net, vat_amount, total_amount, rates, candidates)
    return rows
