"""Buyer address on faded copies (yellow/pink สำเนา of a sales invoice, 2.13).

The customer box on these copies is printed in pale ink. The VLM keeps the house number and the postcode but
invents the แขวง/เขต (654 ถนนพหลโยธิน แขวงจตุจักร เขตดุสิต 10600), or copies the issuer's own address from the
header (205 ซอยท่าข้าม 8 ...). PaddleOCR misreads the pale Thai letters too, but its postcode is reliable and its
letters stay close enough to pick the right sub-district/district among the few that share the postcode
(แนวงรัศทำาพระ เหคาางกอกใหญ่ 10600 -> แขวงวัดท่าพระ เขตบางกอกใหญ่). No extra model call.

* postcode: the one VLM and OCR agree on, else the OCR one beside the address.
* sub-district/district: the address-list pair for that postcode closest to the OCR line and the VLM reading;
  taken only with a clear margin over the next pair.
* the part before แขวง/ตำบล is the VLM's, unless it is the issuer's address: then the OCR first line when it is
  read with confidence, else that part is left out.
V2_BUYER_BOX=0 turns it off."""
import os
import re
from difflib import SequenceMatcher

from . import v2_validate as V
from .v2_exceptions import note

ZIPISH = re.compile(r'(?<![\dA-Za-z])([1-9OolISs][\dOolISs]{4})(?![\dA-Za-z])')
ZIPFIX = str.maketrans({'O': '0', 'o': '0', 'l': '1', 'I': '1', 'S': '5', 's': '5'})
PART_START = re.compile(r'\s*(แขวง|ตำบล|ต\.|เขต|อำเภอ|อ\.)')
BKK = re.compile(r'กรุงเทพ(?:มหานคร|ฯ)?|กทม\.?')
ADDR_LABEL = re.compile(r'^\s*(ที่อยู่|address)\s*$', re.I)


def _thai(s):
    return ''.join(c for c in s or '' if '\u0e01' <= c <= '\u0e4e')


def _sim(a, b):
    a, b = _thai(a), _thai(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def _zips(text):
    from .v2_thai import _names
    zips = _names()[3]
    return [z for z in (m.translate(ZIPFIX) for m in ZIPISH.findall(text or '')) if z in zips]


def _box_lines(page):
    from .v2_verify import _customer_box, _inside
    box = _customer_box(page)
    if box is None:
        return []
    return [b for b in page.blocks if _inside(b, box)]


def _issuer_like(head, page):
    from .v2_verify import _customer_box, _inside
    from .v2_verify import _sim as vsim
    if not head or len(head) < 8:
        return False
    box = _customer_box(page)
    top = [b.text for b in page.blocks if b.bbox[3] <= page.height * 0.2 and not (box and _inside(b, box))]
    return any(vsim(head, t[:len(head) + 4]) >= 0.8 for t in top)


def best_area(zipcode, ocr_line, vlm_tail):
    """(tambon, amphoe, province) for the postcode closest to the OCR and VLM readings, or None without a clear winner."""
    from .v2_thai import address_rows
    rows = [r for r in address_rows() if r[3] == zipcode]
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0][:3]
    def score(r):
        target = r[0] + r[1]
        return max(_sim(ocr_line, target), _sim(vlm_tail, target) * 0.9)
    ranked = sorted(rows, key=score, reverse=True)
    if score(ranked[0]) < 0.4 or score(ranked[0]) - score(ranked[1]) < 0.08:
        return None
    return ranked[0][:3]


def _render(head, area, zipcode, vlm):
    t, a, p = area
    if p == 'กรุงเทพมหานคร':
        prov = (BKK.search(vlm or '') or [None])[0] or 'กรุงเทพมหานคร'
        tail = f'แขวง{t} เขต{a} {prov} {zipcode}'
    else:  # the words the reading used: ตำบล/อำเภอ/จังหวัด spelled out as printed, else the short forms
        v = vlm or ''
        tail = (f"{'ตำบล' if 'ตำบล' in v else 'ต.'}{t} {'อำเภอ' if 'อำเภอ' in v else 'อ.'}{a} "
                f"{'จังหวัด' if 'จังหวัด' in v else 'จ.'}{p} {zipcode}")
    return f'{head} {tail}'.strip() if head else tail


def fix(rec, page):
    if os.getenv('V2_BUYER_BOX', '1') == '0' or not isinstance(rec, dict) or page is None or page.source == 'text_layer':
        return []
    from .v2_registry import ADDR_KEY
    lines = _box_lines(page)
    if not lines:
        return []
    changes = []
    for p, node in [((), rec)] + [((k,), v) for k, v in rec.items() if isinstance(v, dict)]:
        ak = next((k for k in node if isinstance(k, str) and ADDR_KEY.search(k)), None)
        if not ak:
            continue
        cur = node.get(ak) if isinstance(node.get(ak), str) else ''
        # The OCR line that holds the postcode (the second address line on these forms).
        zl = [(b, z) for b in lines for z in _zips(b.text) if not re.search(r'\d{13}', b.text)]
        vz = _zips(cur)
        zipcode = next((z for _, z in zl if z in vz), None) or (zl[0][1] if zl else None) or (vz[-1] if vz else None)
        if not zipcode:
            continue
        ocr_line = next((b.text for b, z in zl if z == zipcode), '')
        m = PART_START.search(cur)
        head, vtail = (cur[:m.start()].strip(), cur[m.start():]) if m else (re.sub(r'\s*\d{5}\s*$', '', cur).strip(), '')
        head = re.sub(r'\s*(สำนักงานใหญ่|สาขา.*)$', '', head).strip()
        area = best_area(zipcode, ocr_line, vtail)
        if area is None:
            continue
        if _issuer_like(head, page) or not head:
            # The VLM took the header address: the OCR first address line, when read with confidence.
            first = [b for b in lines if b.confidence and b.confidence >= 0.9 and re.match(r'\s*\d', b.text) and b.text != ocr_line
                     and not re.search(r'\d{13}', b.text)]
            head = first[0].text.strip() if first else ''
        new = _render(head, area, zipcode, cur)
        if V.fold(new) == V.fold(cur):
            continue
        from .v2_thai import fix_address
        _, _, issues = fix_address(cur)
        t, a, _ = area
        if not issues and t in cur and a in cur and zipcode in cur:
            continue  # the VLM's parts already agree and match the list
        changes.append(note(V.path_str(p + (ak,)), node.get(ak), new, 'buyer_address_area_from_postcode_and_ocr', 'ocr+address_list'))
        node[ak] = new
    return changes
