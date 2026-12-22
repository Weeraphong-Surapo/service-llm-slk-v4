"""Buyer address on faded copies (yellow/pink สำเนา of a sales invoice, 2.13).

The customer box on these copies is printed in pale ink. The VLM reading the whole page invents the district or
copies the issuer's own address from the header (205 ซอยท่าข้าม 8 ...). The Thai OCR model (Typhoon, the service's
reader) reads a full-resolution crop of the customer box much better. Its address replaces the VLM's only when it
is a consistent Thai address (แขวง/ตำบล, เขต/อำเภอ and postcode agree in the address list) and the VLM's is not:
missing, inconsistent, or the issuer's address. V2_BUYER_BOX_READ=0 turns it off."""
import base64
import io
import logging
import os
import re

from PIL import Image

from . import v2_validate as V
from .v2_exceptions import note

LOG = logging.getLogger(__name__)
ADDR_LABEL = re.compile(r'ที่อยู่|address', re.I)
ADDR_END = re.compile(r'เลขประจำตัว|เลขผู้เสียภาษี|tax\s*id|สถานที่ส่ง|send\s*to|โทร|tel\b', re.I)
NAME_AT = re.compile(r'(?:ชื่อลูกค้า|นามผู้ซื้อ|ชื่อผู้ซื้อ)?\s*(?:NAME|SOLD\s*TO)?\s*[:：]?\s*((?:บริษัท|ห้างหุ้นส่วน|หจก|บจก|ร้าน|นาย|นาง|คุณ)[^|\n]*)', re.I)


def _plain(text):
    t = re.sub(r'<[^>]+>', ' ', text or '')
    return re.sub(r'[ \t]+', ' ', t.replace('|', '\n')).strip()


def parse(text):
    """(name, address) from the reader's transcript of a customer box."""
    t = _plain(text)
    m = ADDR_LABEL.search(t)
    addr = None
    if m:
        rest = t[m.end():]
        rest = re.sub(r'^\s*(ADDRESS|ที่อยู่)\s*', '', rest, flags=re.I)
        end = ADDR_END.search(rest)
        addr = re.sub(r'\s+', ' ', rest[:end.start()] if end else rest).strip(' :,')
    nm = NAME_AT.search(t[:m.start()] if m else t)
    name = re.sub(r'\s+', ' ', nm.group(1)).strip() if nm else None
    return name or None, addr or None


def consistent(addr):
    """True when the address names a sub-district/district/province and postcode that exist together."""
    if not isinstance(addr, str) or not addr.strip():
        return False
    from .v2_thai import fix_address, _parts, ZIP
    fixed, _, issues = fix_address(addr)
    return not issues and len(_parts(fixed)) >= 2 and bool(ZIP.search(fixed))


def _issuer_like(addr, page):
    """The address is the one printed in the page header (the issuer's), not the buyer's."""
    from .v2_verify import _sim, _customer_box, _inside
    if not isinstance(addr, str) or page is None:
        return False
    box = _customer_box(page)
    head = [b.text for b in page.blocks if b.bbox[3] <= page.height * 0.2 and not (box and _inside(b, box))]
    first = re.split(r'\s(?:แขวง|ตำบล|ต\.|เขต)', addr)[0]
    return any(len(first) >= 8 and _sim(first, h[:len(first) + 4]) >= 0.8 for h in head)


def _buyer_nodes(rec):
    from .v2_registry import ADDR_KEY
    for p, node in [((), rec)] + [((k,), v) for k, v in rec.items() if isinstance(v, dict)]:
        ak = next((k for k in node if isinstance(k, str) and ADDR_KEY.search(k)), None)
        if ak:
            yield p, node, ak


def fix(rec, page, transcribe):
    """transcribe(base64 png) -> text. Returns change notes."""
    if os.getenv('V2_BUYER_BOX_READ', '1') == '0' or not isinstance(rec, dict) or page is None or page.source == 'text_layer':
        return []
    nodes = list(_buyer_nodes(rec))
    if not nodes:
        return []
    from .v2_verify import _customer_box
    box = _customer_box(page)
    if box is None:
        return []
    changes = []
    for p, node, ak in nodes:
        cur = node.get(ak)
        if consistent(cur) and not _issuer_like(cur, page):
            continue
        try:
            with Image.open(io.BytesIO(page.image)) as im:
                region = im.crop(tuple(int(v) for v in box))
                buf = io.BytesIO(); region.save(buf, format='PNG')
            text = transcribe(base64.b64encode(buf.getvalue()).decode('ascii'))
        except Exception as exc:  # the reader is optional: the VLM reading stands
            LOG.warning('buyer box read failed: %s', type(exc).__name__)
            return changes
        _, addr = parse(text)
        if not addr:
            continue
        from .v2_thai import fix_address
        addr = fix_address(addr)[0]
        if consistent(addr) and not _issuer_like(addr, page) and addr != cur:
            changes.append(note(V.path_str(p + (ak,)), cur, addr, 'buyer_address_from_customer_box_reader', 'reader+address_list'))
            node[ak] = addr
    return changes
