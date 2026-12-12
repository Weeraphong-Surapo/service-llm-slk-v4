"""Thai spelling and address repair for OCR and VLM text (V2_THAI_FIX=0 turns it off).

Two data files ship in app/thai_data:
* thai_words.txt.gz   - the PyThaiNLP word list (Apache-2.0), ~62k words. Used only as a guard:
                        a spelling that is a real word, or part of one, is never changed.
* thai_address.tsv.gz - แขวง/ตำบล, เขต/อำเภอ, จังหวัด, postcode (earthchie/jquery.Thailand.js, MIT), 7,498 rows.

Changes are conservative:
* normalize: ํา -> ำ, เเ -> แ (the same letters typed two ways).
* fix_words: a business word (บริษัท, จำกัด, สำนักงานใหญ่, ...) read with one look-alike letter or one
  missing/extra mark (บธิษัท, จำกด) is restored, only when the misspelling is not a dictionary word.
* fix_address: a place name after แขวง/ตำบล/เขต/อำเภอ/จังหวัด that is not in the address list takes the
  nearest listed name, only when exactly one name is close and it agrees with the postcode and the
  other parts. Parts that are all valid but disagree with each other are reported, never changed.
"""
import gzip
import re
import threading
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name('thai_data')
MARKS = set('\u0E31\u0E34\u0E35\u0E36\u0E37\u0E38\u0E39\u0E3A\u0E47\u0E48\u0E49\u0E4A\u0E4B\u0E4C\u0E4D\u0E33')
_GROUPS = ['ซช', 'ขช', 'ขซ', 'ดตค', 'บปษ', 'มน', 'รธ', 'ภถ', 'ทห', 'ฎฏ', 'พฟ', 'ผฝ', 'ศส', 'วร', 'อฮ', 'ฌณ',
           'ลส', 'ญย', 'เแ', 'ีิืึ', '่้๊๋', 'ุู', 'ำา', 'ัี', '็่']
LOOK = {frozenset((a, b)) for g in _GROUPS for a in g for b in g if a != b}

# Words printed on almost every Thai business document. Kept short on purpose: each one is a word the
# OCR misreads often and that no customer name or item legitimately spells differently.
BUSINESS = '''บริษัท จำกัด มหาชน ห้างหุ้นส่วน ห้างหุ้นส่วนจำกัด สำนักงานใหญ่ สาขาที่ ใบกำกับภาษี ใบเสร็จรับเงิน
ใบส่งสินค้า ใบแจ้งหนี้ ใบลดหนี้ ใบเพิ่มหนี้ ใบวางบิล ใบสั่งซื้อ ใบเสนอราคา เลขประจำตัวผู้เสียภาษี เลขประจำตัว
ผู้เสียภาษี ภาษีมูลค่าเพิ่ม มูลค่าสินค้า จำนวนเงิน รวมเงิน ยอดรวม รวมทั้งสิ้น ราคาต่อหน่วย หน่วยละ รายการ
ส่วนลด ผู้รับเงิน ผู้ส่งสินค้า ผู้รับสินค้า ผู้มีอำนาจลงนาม ลูกค้า ที่อยู่ แขวง ตำบล อำเภอ จังหวัด
กรุงเทพมหานคร โทรศัพท์ โทรสาร ชำระเงิน เงินสด ธนาคาร ครบกำหนด เครดิต ต้นฉบับ สำเนา ตัวอักษร สตางค์
ถ้วน หมู่ที่ ถนน ซอย อาคาร ชั้นที่ เลขที่ วันที่ วันครบกำหนด เงื่อนไข การชำระเงิน ค่าบริการ ค่าขนส่ง
หัก ณ ที่จ่าย ภาษีหัก ผู้ซื้อ ผู้ขาย ผู้จำหน่าย ใบกำกับสินค้า เอกสารออกเป็นชุด'''.split()

_lock = threading.Lock()


@lru_cache(maxsize=1)
def words():
    with gzip.open(DATA / 'thai_words.txt.gz', 'rt', encoding='utf-8') as f:
        ws = {w.strip() for w in f if w.strip()}
    return ws, '\n' + '\n'.join(sorted(ws)) + '\n'


@lru_cache(maxsize=1)
def address_rows():
    with gzip.open(DATA / 'thai_address.tsv.gz', 'rt', encoding='utf-8') as f:
        return [tuple(l.rstrip('\n').split('\t')) for l in f if l.strip()]


@lru_cache(maxsize=1)
def _names():
    rows = address_rows()
    return ({r[0] for r in rows}, {r[1] for r in rows}, {r[2] for r in rows}, {r[3] for r in rows})


def normalize(text):
    return text.replace('\u0E4D\u0E32', '\u0E33').replace('เเ', 'แ') if text else text


def cost(a, b):
    """Edit distance where a look-alike swap or a missing/extra mark costs 0.5."""
    if a == b:
        return 0.0
    prev = [0.0]
    for ch in b:
        prev.append(prev[-1] + (0.5 if ch in MARKS else 1.0))
    for ca in a:
        cur = [prev[0] + (0.5 if ca in MARKS else 1.0)]
        for j, cb in enumerate(b, 1):
            sub = 0.0 if ca == cb else (0.5 if frozenset((ca, cb)) in LOOK else 1.0)
            cur.append(min(prev[j - 1] + sub, prev[j] + (0.5 if ca in MARKS else 1.0),
                           cur[j - 1] + (0.5 if cb in MARKS else 1.0)))
        prev = cur
    return prev[-1]


def _one_edit(w):
    out = set()
    for i, ch in enumerate(w):
        for g in _GROUPS:
            if ch in g:
                out.update(w[:i] + o + w[i + 1:] for o in g if o != ch)
        if ch in MARKS:
            out.add(w[:i] + w[i + 1:])
        if ch == '\u0E33':  # ำ read as ่า / ้า (อ่าเภอ, จ่ากัด)
            out.update(w[:i] + t + w[i + 1:] for t in ('\u0E48\u0E32', '\u0E49\u0E32'))
    for i in range(1, len(w) + 1):
        if w[i - 1] not in MARKS:
            out.update(w[:i] + m + w[i:] for m in '\u0E31\u0E34\u0E35\u0E38\u0E39\u0E48\u0E49\u0E4C')
    out.discard(w)
    return out


@lru_cache(maxsize=1)
def _variants():
    ws, _ = words()
    lex = [w for w in BUSINESS if len(w) >= 4]
    var = {}
    for w in lex:
        for v in _one_edit(w):
            if v not in ws and v not in lex:
                var.setdefault(v, set()).add(w)
    return {v: next(iter(t)) for v, t in var.items() if len(t) == 1}, sorted({len(v) for v in var}, reverse=True)


@lru_cache(maxsize=4096)
def _in_a_word(s):
    return s in words()[1]


def fix_words(text):
    """(text, [(old, new)]) with misread business words restored."""
    if not text or not re.search('[\u0E01-\u0E4E]', text):
        return text, []
    var, lengths = _variants()
    out, fixes, i = [], [], 0
    while i < len(text):
        hit = None
        for n in lengths:
            seg = text[i:i + n]
            if len(seg) == n and seg in var and not (i + n < len(text) and text[i + n] in MARKS) \
                    and text[i] not in MARKS and not _in_a_word(seg):
                hit = seg
                break
        if hit:
            out.append(var[hit]); fixes.append((hit, var[hit])); i += len(hit)
        else:
            out.append(text[i]); i += 1
    return ''.join(out), fixes


LEVEL = {'แขวง': 0, 'ตำบล': 0, 'ต.': 0, 'เขต': 1, 'อำเภอ': 1, 'อ.': 1, 'จังหวัด': 2, 'จ.': 2}
PART = re.compile(r'(แขวง|ตำบล|ต\.|เขต|อำเภอ|อ\.|จังหวัด|จ\.)\s?([\u0E01-\u0E4E]{2,}(?:\s(?=ฯ))?)')
ZIP = re.compile(r'(?<!\d)([1-9]\d{4})(?!\d)')
BANGKOK = re.compile(r'กรุงเทพ(?:มหานคร|ฯ)?|กทม\.?')


def _parts(text):
    found = []
    for m in PART.finditer(text):
        name = m.group(2).strip()
        # "แขวงบางระมาดเขตตลิ่งชัน": a run that holds the next part's keyword ends there
        cut = re.search(r'แขวง|ตำบล|เขต|อำเภอ|จังหวัด', name[1:])
        if cut:
            name = name[:cut.start() + 1]
        found.append((LEVEL[m.group(1)], m.start(2), m.start(2) + len(name), name))
    return found


def fix_address(text):
    """(text, [(old, new)], issues) for one address string."""
    if not text or not re.search('[\u0E01-\u0E4E]', text):
        return text, [], []
    tambons, amphoes, provinces, zips = _names()
    known = (tambons, amphoes, provinces)
    rows = address_rows()
    parts = _parts(text)
    zm = [z for z in ZIP.findall(text) if z in zips]
    zipcode = zm[-1] if zm else None
    bkk = bool(BANGKOK.search(text))
    have = {}
    for lv, s, e, name in parts:
        if lv not in have and name in known[lv] or (lv == 2 and BANGKOK.fullmatch(name)):
            have[lv] = 'กรุงเทพมหานคร' if lv == 2 and BANGKOK.fullmatch(name) else name
    if 2 not in have and bkk:
        have[2] = 'กรุงเทพมหานคร'

    def pool(skip):
        keys = [(3, zipcode)] + [(lv, v) for lv, v in have.items() if lv != skip]
        sel = rows
        for idx, val in keys:
            if val is None:
                continue
            nxt = [r for r in sel if r[idx] == val]
            if nxt:
                sel = nxt
        return sel if sel is not rows else []

    fixes, repl = [], []
    for lv, s, e, name in parts:
        if name in known[lv] or (lv == 2 and BANGKOK.fullmatch(name)) or len(name) < 3:
            continue
        cands = {r[lv] for r in pool(lv)}
        if not cands:
            continue
        scored = sorted((cost(name, c), c) for c in cands)
        best = scored[0]
        limit = 1.0 if len(name) <= 6 else 1.5
        if best[0] <= limit and (len(scored) == 1 or scored[1][0] > best[0]) and not _karan_only(name, best[1]):
            repl.append((s, e, best[1])); fixes.append((name, best[1])); have.setdefault(lv, best[1])
    if parts and not _agree(rows, have, zipcode):
        # A listed name that does not fit: one look-alike letter away from the only name that fits
        # the postcode and every other part (แขวงคลองสาม in 10600 -> คลองสาน).
        for lv, s, e, name in parts:
            if have.get(lv) != name or any(r[0] == s for r in repl):
                continue
            others = {k: v for k, v in have.items() if k != lv}
            fit = {r[lv] for r in rows if all(r[k] == v for k, v in others.items()) and (zipcode is None or r[3] == zipcode)}
            near = [c for c in fit if cost(name, c) <= 0.5 and not _karan_only(name, c)]
            if len(near) == 1 and (zipcode or len(others) >= 2):
                repl.append((s, e, near[0])); fixes.append((name, near[0])); have[lv] = near[0]
    for s, e, new in sorted(repl, reverse=True):
        text = text[:s] + new + text[e:]
    issues = [] if _agree(rows, have, zipcode) or len(have) + (zipcode is not None) < 2 else ['address_parts_disagree']
    return text, fixes, issues


def _agree(rows, have, zipcode):
    return any(all(r[lv] == v for lv, v in have.items()) and (zipcode is None or r[3] == zipcode) for r in rows)


def _karan_only(a, b):
    """Names that differ only by ์ are two spellings of one place (จักรวรรดิ / จักรวรรดิ์): keep the printed one."""
    return a.replace('\u0E4C', '') == b.replace('\u0E4C', '')


def fix_text(text, address=True):
    """normalize + business words + (optionally) every address-looking line. Returns (text, fixes)."""
    if not text:
        return text, []
    new = normalize(text)
    fixes = [('ํา', 'ำ')] if new != text and 'ํา' in text else []
    new, f = fix_words(new)
    fixes += f
    if address:
        lines = new.split('\n')
        for n, line in enumerate(lines):
            if PART.search(line):
                lines[n], f, _ = fix_address(line)
                fixes += f
        new = '\n'.join(lines)
    return new, fixes
