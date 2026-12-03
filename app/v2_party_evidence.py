"""Conservative role evidence from one page of invoice OCR; no model dependencies."""
import re
from html.parser import HTMLParser

_ROLES = {
    'seller': r'seller|supplier|vendor|issued by|insurer|ผู้ขาย|ผู้จำหน่าย|ผู้ให้บริการ|ผู้รับประกันภัย',
    'buyer': r'buyer|customer|bill(?:ed)? to|purchaser|policyholder|ผู้ซื้อ|ลูกค้า|ผู้รับบริการ|(?:ชื่อและที่อยู่)?ผู้เอาประกันภัย',
}
_HEADINGS = {k: re.compile(rf'^(?:{v})(?=[\s:：]|$)\s*[:：]?\s*', re.I)
             for k, v in _ROLES.items()}
_EMBEDDED_ROLE = re.compile(r'(?<![a-z])(?:' + '|'.join(_ROLES.values()) + r')(?![a-z])', re.I)
_ORG_NAME = re.compile(r"(?:[a-z][a-z .,&'-]{0,120} (?:ltd\.?|limited|inc\.?|llc)|"
                       r"(?:บริษัท|ห้างหุ้นส่วนจำกัด)\s*[ก-๙a-z .&'-]{1,120}จำกัด(?: \(มหาชน\))?)", re.I)
_ADDRESS = re.compile(r'^(?:address|ที่อยู่)\s*[:：]\s*\S', re.I)
_TAX = r'(?:tax(?:payer)?\s*(?:id(?:entification)?(?:\s*(?:number|no\.?))?|number)|เลข(?:ประจำตัว)?ผู้เสียภาษี(?:อากร)?)'
_BRANCH = r'(?:branch(?:\s+(?:code|number|no\.?))?|(?:รหัส|เลขที่)?สาขา(?:ที่)?)'
_LABEL = re.compile(rf'(?<!\S)(?:(?P<tax_id>{_TAX})|(?P<branch_code>{_BRANCH}))(?=[\s:：#]|$)\s*[:：#]?\s*', re.I)
_FIELDS = ('name', 'tax_id', 'branch_code')
# Insurance OCR sometimes inserts a premium cell in the policyholder name row.
# Admit that shape only with the exact heading and a company + attached ID.
_POLICYHOLDER_ROW = re.compile(
    r'^(?:ชื่อและที่อยู่|ซื่อและที่อยู)ผู้เอาประกันภัย[ \t]*\n'
    r'[ \t]*[0-9,]+\.[0-9]{2}[ \t]+บาท[ \t]*\n'
    r'(?=[ \t]*บริษัท[ \t]+[^\n]{1,120}จำกัด[ \t]+\([0-9]{13}\)[ \t]*$)', re.M)
_QUALIFIED = [
    (role, field, re.compile(
        rf"(?:(?:{heading})(?:['’]s)?\s+(?:{label})|"
        rf"(?:{label})\s*(?:ของ|of\s+)?\s*(?:{heading}))"
        rf"(?=[\s:：#])\s*[:：#]?\s*(.*)", re.I))
    for role, heading in _ROLES.items()
    for field, label in [('branch_code', _BRANCH), ('tax_id', _TAX)]
]


class _VisibleText(HTMLParser):
    """A cell boundary is a hard stop, not whitespace connecting two parties."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def _boundary(self, tag):
        if tag == 'br':
            return '\n'
        return ' ' if tag in ('span', 'b', 'strong', 'i', 'em') else '\n\n'

    def handle_starttag(self, tag, attrs):
        self.parts.append(self._boundary(tag))
        if tag in ('script', 'style'):
            self.hidden = True

    def handle_endtag(self, tag):
        self.parts.append(self._boundary(tag))
        if tag in ('script', 'style'):
            self.hidden = False

    def handle_startendtag(self, tag, attrs):
        self.parts.append(self._boundary(tag))

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _checksum(value):
    check = sum(int(n) * (13 - i) for i, n in enumerate(value[:12]))
    return (11 - check % 11) % 10 == int(value[-1])


def _valid_token(field, token):
    if field == 'tax_id':
        return token if re.fullmatch('[0-9]{13}', token) and _checksum(token) else None
    return token if re.fullmatch('[0-9]{5}', token) else None


def _collect(transcript, names):
    facts = {role: {field: set() for field in _FIELDS} for role in _ROLES}
    role = None
    expect_name = False
    heading_index = -1
    visible = _VisibleText()
    visible.feed(transcript)
    visible.close()
    text = _POLICYHOLDER_ROW.sub('ผู้เอาประกันภัย\n', ''.join(visible.parts))
    for index, line in enumerate(text.splitlines()):
        line = line.strip()
        qualified = next(((r, f, m[1]) for r, f, pattern in _QUALIFIED
                          if (m := pattern.fullmatch(line))), None)
        if qualified:
            r, field, token = qualified
            facts[r][field].add(_valid_token(field, token))
            role = None  # The role qualifies only this field, not subsequent rows.
            continue
        for key, heading in _HEADINGS.items():
            if match := heading.match(line):
                line = line[match.end():]
                role = None if role and expect_name and not line else key
                heading_index = index
                expect_name = True
                break
        else:
            if not line:
                role = None
        if not role or index - heading_index > 5 or _EMBEDDED_ROLE.search(line):
            role = None
            continue
        if not line:  # stand-alone role heading
            continue
        labels = list(_LABEL.finditer(line))
        prefix = line[:labels[0].start()].strip() if labels else line
        attached = re.fullmatch(r'(.+?)\s+\(([0-9]{13})\)', prefix)
        name = attached[1] if attached else prefix
        if expect_name and name and (name in names or _ORG_NAME.fullmatch(name)):
            facts[role]['name'].add(name)
            if attached:
                facts[role]['tax_id'].add(attached[2] if _checksum(attached[2]) else None)
        elif not labels and not expect_name and _ADDRESS.match(line):
            continue
        elif prefix or not labels:
            role = None
            continue
        expect_name = False
        for i, label in enumerate(labels):
            end = labels[i+1].start() if i+1 < len(labels) else len(line)
            token = line[label.end():end].strip()
            field = 'tax_id' if label.lastgroup == 'tax_id' else 'branch_code'
            facts[role][field].add(_valid_token(field, token))
    return facts


def _table_zones(text, facts):
    """Recognized source blocks only; never use the candidate ordering as role evidence."""
    tables=re.findall(r'<table\b[^>]*>(.*?)</table>', text, re.I|re.S)
    if not tables:return
    cells=lambda s: [re.sub(r'\s+',' ',re.sub(r'<[^>]*>',' ',c)).strip() for c in re.findall(r'<td\b[^>]*>(.*?)</td>',s,re.I|re.S)]
    rows=[cells(r) for r in re.findall(r'<tr\b[^>]*>(.*?)</tr>',tables[0],re.I|re.S)]
    flat=[' '.join(row) for row in rows]
    def add(role,block,attached=False):
        names=re.findall(r'(?:บริษัท|บ\.|ม\.)\s*[^()<>:]{1,85}?(?:จำกัด|จากัด)',block)
        if len(set(names))!=1:return
        pattern=r'(?:เลข(?:ที่)?(?:ประจำตัว)?ผู้เสียภาษี(?:อากร)?\s*[:：]?\s*|tax id\s*[:：]?\s*)([0-9]{13})(?![0-9])'
        ids=re.findall(pattern,block,re.I)
        if attached:ids+=re.findall(re.escape(names[0])+r'\s*\(([0-9]{13})\)',block)
        if len(set(ids))!=1 or not _checksum(ids[0]):return
        facts[role]['name'].add(names[0]);facts[role]['tax_id'].add(ids[0])
    for i,row in enumerate(rows):
        for cell in row:
            if cell.startswith('ลูกค้า '): add('buyer',cell)
        if any(c.startswith('ลูกค้า ') for c in row):
            for prev in rows[:i]:
                if any('เลขที่' in c and 'วันที่' in c for c in prev):add('seller',prev[0])
        if flat[i]=='ชื่อและที่อยู่ผู้เอาประกันภัย' and i+1<len(rows):
            for c in rows[i+1]:add('buyer',c,attached=True)
    # Fuel receipt profile: two separately identified parties either side of the
    # sale metadata or POS block, with explicit vehicle registration after buyer.
    if not re.search(r'diesel',text,re.I):return
    vehicle=next((i for i,r in enumerate(flat) if r.startswith('ทะเบียนรถ')),None)
    pivot=next((i for i,r in enumerate(flat) if 'POS ID' in r or re.search(r'วันที่\s+\d+/\d+/\d+\s+เวลา',r)),None)
    if pivot is None or vehicle is None or pivot>=vehicle:return
    for role,section in [('seller',flat[:pivot]),('buyer',flat[pivot+1:vehicle])]:
        for i,r in enumerate(section):
            if not re.search(r'เลข(?:ที่)?(?:ประจำตัว)?ผู้เสียภาษี',r):continue
            prior=section[max(0,i-5):i+1]; org=next((k for k in reversed(range(len(prior))) if re.search(r'(?:บริษัท|บ\.|ม\.).*?(?:จำกัด|จากัด)',prior[k])),None)
            if org is not None:add(role,' '.join(prior[org:]))


def ground_parties(candidate, transcript: str) -> None:
    """Update the finalize-local candidate's parties and warnings in place."""
    facts = _collect(transcript, {candidate.seller.name, candidate.buyer.name})
    _table_zones(transcript,facts)
    if len(facts['buyer']['tax_id'] & facts['seller']['tax_id'] - {None}):
        for f in facts.values():f['tax_id']={None}
        candidate.warnings.append('party_tax_id_role_conflict')
    for role, fields in facts.items():
        variants=fields['name']
        if len(variants)>1 and len({re.sub(r'\s*\(สำนักงานใหญ่\)$','',n) for n in variants})==1:
            fields['name']={max(variants,key=len)}
        party = getattr(candidate, role)
        conflict = len(fields['name']) > 1 or len(fields['tax_id'] - {None}) > 1
        for field, values in fields.items():
            old = getattr(party, field)
            value = next(iter(values)) if not conflict and len(values) == 1 else None
            setattr(party, field, value)
            if value is None:
                reason = 'ambiguous' if conflict else 'unconfirmed' if old or values else 'missing'
            elif old != value:
                reason = 'corrected' if old else 'recovered'
            else:
                continue
            candidate.warnings.append(f'{role}.{field}:{reason}')
