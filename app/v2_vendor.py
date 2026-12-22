"""Creditor (vendor) master record read from one scanned invoice or receipt, e.g. 1.1.1 รายละเอียดเจ้าหนี้.

The VLM reads the whole page; PaddleOCR reads the same page independently. On scanned purchase documents the VLM
often takes the buyer (our own company) as the creditor, misspells the vendor's Thai name (สยาม -> ซายาม), puts
a POS id or a document number in TaxNo and the customer code, document number, postcode or phone in Code. This
module corrects those with OCR evidence and the task's own rules:

* TaxNo: the topmost check-digit-valid id printed outside the buyer area, in the upper half of the content. A value
  that is our own/the buyer's id or not printed on the page is replaced by it; a value that is not 13 digits (a POS
  id) is replaced by it or cleared. A 13-digit value with a failing check digit is kept.
* Name1: the company line printed above the vendor's id. It replaces a name that is the buyer's, not a party
  name, or English where a Thai name is printed. Two Thai spellings of one name are settled by a crop re-read and
  the Thai dictionary.
* Code: the vendor's tax id when the task defines the code that way; null on an invoice when the task allows a
  code only from a creditor register.
Pages that are registers (a รหัสเจ้าหนี้ column) or hold several records are left alone."""
import re

from . import v2_validate as V
from .v2_exceptions import note

REGISTER_HEADER = re.compile(r'รหัสเจ้าหนี|ชื่อเจ้าหนี|vendor\s*code|supplier\s*code|creditor\s*code', re.I)
# The task defines Code as the vendor's 13-digit tax id (several wordings seen in client prompts).
CODE_IS_TAX = re.compile(
    r'รหัส\S{0,12}\s*=\s*(ใช้)?\s*เลข(ประจำตัว)?ผู้เสียภาษี'
    r'|code\s*[:=]\s*(ต้อง)?(เท่ากับ|=)?\s*tax\s*no'
    r'|code\s*[:=]\s*(ใช้)?\s*เลข(ประจำตัว)?ผู้เสียภาษี'
    r'|code\s*[:=][^\n]{0,80}ถ้าไม่มี\S*\s*(ให้)?ใช้เลข(ประจำตัว)?ผู้เสียภาษี'
    r'|ใช้เลข(ประจำตัว)?ผู้เสียภาษี[^\n]{0,40}เป็นรหัสเจ้าหนี้'
    r'|code\s*=\s*(the\s*)?(13-digit\s*)?tax\s*id', re.I)
# The task allows a code only from a creditor register and forbids the tax id or a bill number in its place.
CODE_REGISTER_ONLY = re.compile(r'ห้ามใช้เลขภาษี\s*เลขที่บิล|code:\s*รหัสเจ้าหนี้ของทะเบียน', re.I)
THAI_FIRST = re.compile(r'ชื่อ(นิติบุคคล)?ภาษาไทย|ภาษาไทยเป็นหลัก|ไม่ใช้ชื่อ(ภาษา)?อังกฤษ', re.I)
PARTY = re.compile(r'^\s*(บริษัท|บจก|บมจ|บจ\.|ห้างหุ้นส่วน|หจก|หสน|ร้าน|นาย|นาง|น\.ส|คุณ|สหกรณ์|มูลนิธิ|สมาคม|ธนาคาร|การไฟฟ้า|การประปา'
                   r'|สถานีบริการ|โรงแรม|โรงพยาบาล|[A-Z0-9&.,\' -]{2,}\b(co|company|ltd|limited|inc|corp|corporation|partnership)\b)', re.I)
COMPANY_LINE = re.compile(r'บ.?ิ?ษ.?ั?ท|บจก|บมจ|ห้างหุ้นส่วน|หจก|จำกัด|จากด|ร้าน|สถานีบริการ', re.I)
NOT_NAME = re.compile(r'digital|signed|ลงนาม|ใบกำกับ|ใบเสร็จ|tax\s*invoice|receipt|ลูกค้า|customer|ผู้ซื้อ|ผู้รับ|เลขประจำตัว', re.I)


def _thai(s):
    return bool(re.search('[\u0e01-\u0e4e]', s or ''))


def coverage(name):
    """Share of the Thai letters in name (legal forms removed) covered by dictionary words."""
    from .v2_thai import words
    from .v2_verify import _core
    s = ''.join(c for c in _core(name) if '\u0e01' <= c <= '\u0e4e')
    if not s:
        return 0.0
    ws = words()[0]
    best = [0] * (len(s) + 1)
    for i in range(1, len(s) + 1):
        best[i] = best[i - 1]
        for j in range(max(0, i - 20), i - 1):
            if s[j:i] in ws:
                best[i] = max(best[i], best[j] + i - j)
    return best[-1] / len(s)


def _clean_name(text):
    from .v2_thai import fix_words, normalize
    t = re.split(r'\s*[:：]\s*|\s{2,}', normalize(text).strip())[0]
    t = fix_words(t)[0]
    return re.sub(r'\s+', ' ', t).strip(' ,')


def is_register(page):
    return any(REGISTER_HEADER.search(b.text) for b in page.blocks)


BUYER_AREA_LABEL = re.compile(r'^\s*ชื่อและที่อยู่|^\s*(ชื่อ)?ลูกค้า|^\s*customer\s*(name)?\s*$|นามผู้ซื้อ|ชื่อผู้ซื้อ|ได้รับเงินจาก|sold\s*to|bill\s*to|^\s*ผู้ซื้อ', re.I)


def _buyer_areas(page):
    """[(x0, y0, x1, y1)] below each buyer label (ลูกค้า / Customer / ได้รับเงินจาก) in the left part of the page, when
    the form has none of the labels the customer-box rule knows. «สำหรับลูกค้า» on the copy mark is not a label."""
    lab = [b for b in page.blocks if BUYER_AREA_LABEL.search(b.text) and 'สำหรับ' not in b.text
           and b.bbox[0] < page.width * 0.4 and page.height * 0.05 < b.bbox[1] < page.height * 0.6]
    return [(0, max(0, b.bbox[1] - 30), page.width * 0.56, min(page.height, b.bbox[1] + page.height * 0.12)) for b in lab]


def fix(node, k, pre, page, rows, changes, read, task, own_ids=()):
    from .v2_verify import _customer_box, _inside, _same_party, _sim, ocr_tax_ids
    if is_register(page):
        return
    boxes = [x for x in [_customer_box(page)] + _buyer_areas(page) if x]
    in_box = lambda b: any(_inside(b, x) for x in boxes)
    ids = ocr_tax_ids(page, rows)
    own = set(own_ids or ()) | {d for d, b, side in ids if side == 'buyer' or in_box(b)}
    vendor = {}
    for d, b, side in sorted(ids, key=lambda x: x[1].bbox[1]):
        if d not in own:
            vendor.setdefault(d, (b, side))
    buyer_names = [b.text for b in page.blocks if in_box(b) and COMPANY_LINE.search(b.text)]
    # The id a wrong TaxNo is replaced with: the issuer prints its id first, so the topmost clean OCR id outside
    # the buyer area, and only in the upper half of the printed content (a receipt prints the buyer below the items).
    top = min((b.bbox[1] for b in page.blocks), default=0)
    bottom = max((b.bbox[3] for b in page.blocks), default=page.height)
    upper = [d for d, (b, side) in vendor.items() if side != 'repaired' and (b.bbox[1] - top) < 0.5 * max(1.0, bottom - top)]
    replacement = upper[0] if upper else None

    # TaxNo
    raw = node.get(k['tax'])
    cur = V.tax_id_digits(raw)
    digits = re.sub(r'[\s-]', '', raw) if isinstance(raw, str) else ''
    own_vendor = bool(cur and cur in own) or digits in own
    # Not a 13-digit number at all (a POS id, a short run). A 13-digit value whose check digit fails is kept:
    # real ids printed on these forms fail it too.
    invalid = raw not in (None, '') and not re.fullmatch(r'\d{13}', digits)
    # A 13-digit value OCR did not see is kept: on receipts the issuer's id is often too faint for OCR while the
    # buyer's prints clearly, so "the one id OCR sees" is not evidence.
    proven = any(c.get('field') == V.path_str(pre(k['tax'])) for c in changes)
    if (own_vendor or invalid) and not proven and (replacement or invalid):
        new = replacement
        if new != raw:
            changes.append(note(V.path_str(pre(k['tax'])), raw, new,
                                'vendor_tax_id_not_own_company' if own_vendor else 'vendor_tax_id_from_ocr' if new else 'vendor_tax_id_unreadable_cleared',
                                'ocr+rule'))
            node[k['tax']] = new
    tax = V.tax_id_digits(node.get(k['tax']))

    # Name1
    name = node.get(k['name']) if isinstance(node.get(k['name']), str) else None
    anchor = vendor[tax][0] if tax in vendor else None
    cand = None
    if anchor is not None:
        h = max(1.0, anchor.bbox[3] - anchor.bbox[1])
        above = [b for b in page.blocks if COMPANY_LINE.search(b.text) and not NOT_NAME.search(b.text) and not in_box(b)
                 and -0.5 * h <= anchor.bbox[1] - b.bbox[1] <= 14 * h and abs(b.bbox[0] - anchor.bbox[0]) < page.width * 0.3
                 and (b.confidence or 1) >= 0.85 and not any(_same_party(b.text, x) for x in buyer_names)]
        # The issuer prints its Thai name first: the topmost company line above the id.
        thai = [b for b in above if _thai(b.text)]
        pick = min(thai or above, key=lambda b: b.bbox[1]) if above else None
        cand = _clean_name(pick.text) if pick is not None else None
        if cand and not PARTY.match(cand):
            cand = None
    if cand:
        buyerish = bool(name) and (any(_same_party(name, x) for x in buyer_names) or own_vendor)
        # The buyer's name goes only when its id went too (TaxNo moved off our/the buyer's id just now); otherwise
        # the id is most likely the buyer's as well and a vendor name beside it would mix two parties.
        moved = (own_vendor and tax and tax == replacement) or any(
            c.get('field') == V.path_str(pre(k['tax'])) and V.tax_id_digits(c.get('from')) in own and c.get('to') == tax for c in changes)
        if buyerish and not moved:
            cand = None
    if cand:
        reason = None
        if not name or not PARTY.match(name) or buyerish:
            reason = 'vendor_name_from_ocr_header'
        elif not _thai(name) and _thai(cand) and THAI_FIRST.search(task or ''):
            reason = 'vendor_thai_name_from_ocr_header'
        elif _thai(name) and _thai(cand) and V.fold(name) != V.fold(cand) and _sim(name, cand) >= 0.6:
            options = [name, cand]
            if read is not None:
                got = read(pick, 'ชื่อบริษัทผู้ออกเอกสารตามที่พิมพ์ในบรรทัดนี้ สะกดตามภาพทุกตัวอักษร')
                options += [_clean_name(g) for g in got or [] if isinstance(g, str) and PARTY.match(_clean_name(g))]
            score = lambda x: (sum(V.fold(o) == V.fold(x) for o in options), coverage(x), x == name)
            best = max(options, key=score)
            if V.fold(best) != V.fold(name) and coverage(best) > coverage(name):
                cand, reason = best, 'vendor_name_spelling_ocr_and_dictionary'
        if reason and cand != name:
            changes.append(note(V.path_str(pre(k['name'])), name, cand, reason, 'ocr+rule'))
            node[k['name']] = cand
            if buyerish:  # the buyer's address and phone came with the buyer's name
                for f in ('addr', 'tel'):
                    if k.get(f) and node.get(k[f]) is not None:
                        changes.append(note(V.path_str(pre(k[f])), node[k[f]], None, 'buyer_field_in_vendor_record_cleared', 'ocr+rule'))
                        node[k[f]] = None

    # Code
    code = node.get(k['code'])
    t = node.get(k['tax'])
    tax = tax or (re.sub(r'[\s-]', '', t) if isinstance(t, str) and re.fullmatch(r'\d{13}', re.sub(r'[\s-]', '', t)) else None)
    if CODE_IS_TAX.search(task or ''):
        if tax and code != tax:
            changes.append(note(V.path_str(pre(k['code'])), code, tax, 'master_code_is_tax_id', 'rule'))
            node[k['code']] = tax
        elif not tax and code not in (None, '') and not V.tax_id_digits(code):
            changes.append(note(V.path_str(pre(k['code'])), code, None, 'master_code_is_tax_id_unreadable', 'rule'))
            node[k['code']] = None
    elif CODE_REGISTER_ONLY.search(task or '') and code not in (None, ''):
        changes.append(note(V.path_str(pre(k['code'])), code, None, 'vendor_code_not_on_invoice', 'rule'))
        node[k['code']] = None
