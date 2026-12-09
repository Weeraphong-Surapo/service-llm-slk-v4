"""VLM exception handler: Qwen3-VL re-reads only the regions the validator flagged.

The VLM gets a crop around the OCR blocks behind one value plus nearby OCR text for orientation
(never the value being checked, so it cannot simply agree). It returns candidate readings with
evidence; it never writes the result. A rule in v2_validate decides whether a candidate replaces the
OCR value. Anything not proven stays as read and is listed for review.
"""
import base64
import json
import logging
import os
import re
import time
from decimal import Decimal

from fastapi import HTTPException

from . import v2_metrics as metrics
from . import v2_validate as V
from .v2_ocr import crop
from .v2_output_shape import object_shape

LOG = logging.getLogger(__name__)
CANDIDATES = object_shape({'candidates': {'type': 'array', 'items': {'type': 'string', 'maxLength': 80}, 'maxItems': 3},
                           'evidence': {'anyOf': [{'type': 'string', 'maxLength': 160}, {'type': 'null'}]},
                           'confidence': {'anyOf': [{'type': 'number'}, {'type': 'null'}]}})


def note(field, original, corrected, reason, source):
    """One audit entry. `from`/`to` keep the existing corrections format; the rest is the new trail."""
    return {'field': field, 'from': original, 'to': corrected, 'reason': reason,
            'original_value': original, 'corrected_value': corrected, 'source': source}


def _aligned(cands, cur):
    """The VLM may read the whole line ("เลขที่ IV690230"); keep the token that lines up with the OCR value."""
    for c in cands:
        for t in re.findall(r'[^\s:：]+', c):
            if abs(len(t) - len(cur)) <= 1 and V.digits_close(t, cur, 1):
                return t
    return cands[0]


class Handler:
    def __init__(self, page, layout, chat, *, enabled=None, max_calls=None, threshold=None):
        self.page, self.layout, self.chat = page, layout, chat
        self.enabled = (os.getenv('V2_VLM_ENABLED', '1') != '0') if enabled is None else enabled
        self.max_calls = int(os.getenv('V2_VLM_MAX_CALLS', '6')) if max_calls is None else max_calls
        self.threshold = float(os.getenv('V2_OCR_CONFIDENCE_THRESHOLD', '0.85')) if threshold is None else threshold
        self.calls = 0
        self.by_id = {b.id: b for b in page.blocks}
        self.corrections, self.review, self.audit = [], [], []

    # -- plumbing ---------------------------------------------------------------------
    def _bbox(self, ids):
        bs = [self.by_id[i] for i in ids if i in self.by_id]
        if not bs:
            return None
        return (min(b.bbox[0] for b in bs), min(b.bbox[1] for b in bs), max(b.bbox[2] for b in bs), max(b.bbox[3] for b in bs))

    def _context(self, ids):
        """OCR text of the rows around the blocks, without the blocks themselves."""
        rows = self.layout.rows
        idx = [i for i, r in enumerate(rows) if any(b.id in ids for b in r.blocks)]
        if not idx:
            return ''
        lines = []
        for i in range(max(0, min(idx) - 1), min(len(rows), max(idx) + 2)):
            t = ' | '.join(b.text for b in rows[i].blocks if b.id not in ids)
            if t:
                lines.append(t)
        return '\n'.join(lines)[:600]

    def ask(self, ids, what, bbox=None, schema=None, extra=''):
        """One crop read. Returns the parsed reply dict, or None when the budget is spent or the call fails."""
        if not self.enabled or self.calls >= self.max_calls:
            return None
        bbox = bbox or self._bbox(ids)
        if bbox is None:
            return None
        self.calls += 1; metrics.current().vlm_calls += 1
        context = self._context(ids)
        prompt = ('ภาพนี้ครอปจากเอกสารหน้าหนึ่ง ' + (f'ข้อความรอบข้างที่ OCR อ่านได้ (ใช้เพื่อหาตำแหน่งเท่านั้น): «{context}» ' if context else '')
                  + f'อ่าน{what}ในภาพทีละตัวอักษรตามที่พิมพ์จริง แยกตัวอักษรที่หน้าตาคล้ายกันให้ชัด เช่น I กับ T กับ 1, O กับ 0, S กับ 5 '
                  + 'ห้ามเดาและห้ามคำนวณ ' + extra)
        if schema is None:
            prompt += 'ตอบ candidates เป็นค่าที่อ่านได้เรียงจากมั่นใจที่สุด ไม่เกิน 3 ค่า evidence บอกสิ่งที่เห็น confidence 0-1'
        started = time.monotonic()
        try:
            img = base64.b64encode(crop(self.page, bbox)).decode()
            reply = self.chat(os.getenv('V2_STRUCTURER', 'qwen3-vl:8b-instruct'), img, [{'role': 'user', 'content': prompt}],
                              schema or CANDIDATES, num_predict=int(os.getenv('V2_VLM_CROP_MAX_TOKENS', '384')))
            return json.loads(reply)
        except (ValueError, TypeError, OSError, HTTPException) as exc:
            LOG.warning('v2 crop read failed: %s', getattr(exc, 'detail', type(exc).__name__))
            return None
        finally:
            metrics.current().add('vlm', time.monotonic() - started)

    def flag(self, path, value, reason, **extra):
        self.review.append({'field': V.path_str(path), 'value': value, 'reason': reason, **extra})

    def fix(self, rec, path, old, new, reason, source):
        V.put(rec, path, new)
        self.corrections.append(note(V.path_str(path), old, new, reason, source))

    # -- issue handlers ---------------------------------------------------------------
    def tax_id(self, rec, path, ev, other_id):
        cur = V.get(rec, path)
        ids = ev['blocks']
        bbox = self._bbox(ids) if ids else (0, 0, self.page.width, self.page.height * 0.45)
        r = self.ask(ids, 'เลขประจำตัวผู้เสียภาษี 13 หลัก', bbox=bbox)
        got = V.decide_tax_id(cur, (r or {}).get('candidates') or [], other_id)
        if got:
            self.fix(rec, path, cur, got, 'tax_id_checksum_valid_reread', 'vlm_candidate+rule')
        else:
            self.flag(path, cur, 'tax_id_invalid_checksum')

    def identifier(self, rec, path, ev):
        cur = V.get(rec, path)
        r = self.ask(ev['blocks'], 'รหัสหรือเลขที่ในบรรทัดนี้ (ตัวอักษรนำหน้า ตัวเลข และเครื่องหมาย)')
        cands = [c.strip() for c in (r or {}).get('candidates') or [] if isinstance(c, str) and c.strip()]
        if not cands:
            return
        top = _aligned(cands, cur)
        self.audit.append({'field': V.path_str(path), 'ocr': cur, 'vlm': top})
        if V.compact_id(top) == V.compact_id(cur):
            return
        why = V.pattern_fix(cur, top)
        if why:
            self.fix(rec, path, cur, top, why, 'vlm_candidate+rule')
        elif V.digits_close(top, cur, 1):
            self.flag(path, cur, 'ocr_vlm_disagree', vlm_candidate=top)

    def number(self, rec, path, ev):
        cur = V.get(rec, path)
        r = self.ask(ev['blocks'], 'ตัวเลขจำนวนเงินหรือจำนวนในบริเวณนี้')
        nums = [n for c in (r or {}).get('candidates') or [] for n in V.numbers_in(str(c))]
        if not nums:
            self.flag(path, cur, 'ocr_low_confidence_unconfirmed'); return
        if any(abs(n - Decimal(str(cur))) < Decimal('0.005') for n in nums):
            return
        top = nums[0]
        if (ev['confidence'] or 0) < self.threshold and V.digits_close(top, cur):
            new = int(top) if isinstance(cur, int) and top == int(top) else float(top)
            self.fix(rec, path, cur, new, 'ocr_low_confidence_reread', 'vlm_candidate+rule')
        else:
            self.flag(path, cur, 'ocr_vlm_disagree', vlm_candidate=float(top))

    def amounts(self, rec, paths, evs, check, reason):
        """Re-read the amounts behind a failed equation; accept only a set that satisfies it and changes one value."""
        ids = [i for e in evs for i in e['blocks']]
        keys = [V.path_str(p) for p in paths]
        schema = object_shape({k.replace('.', '_').replace('[', '_').replace(']', ''): {'anyOf': [{'type': 'number'}, {'type': 'null'}]} for k in keys})
        names = list(schema['properties'])
        r = self.ask(ids, 'จำนวนเงินของแต่ละช่องต่อไปนี้: ' + ', '.join(p[-1] if isinstance(p[-1], str) else str(p[-1]) for p in paths),
                     schema=schema, extra='ตอบเป็นตัวเลขตามช่องที่ขอ ถ้าไม่เห็นให้ null')
        if r:
            new = [r.get(n) for n in names]
            old = [V.get(rec, p) for p in paths]
            changed = [i for i, (a, b) in enumerate(zip(old, new)) if V._num(b) and not V._close(a, b)]
            weak = [i for i, e in enumerate(evs) if e.get('status') != 'exact' or (e.get('confidence') or 0) < self.threshold]
            # Only the value whose OCR evidence is weak may change: a confidently read amount is not overruled.
            if len(changed) == 1 and changed[0] in weak and all(V._num(b) for b in new) and check(new) \
                    and V.digits_close(old[changed[0]], new[changed[0]]):
                i = changed[0]
                self.fix(rec, paths[i], old[i], new[i], reason + '_reread', 'vlm_candidate+rule'); return
        self.flag(paths[-1], V.get(rec, paths[-1]), reason + '_mismatch')


    def key_fields(self, rec, schema, keys, reasons, ev):
        """Full-page VLM read of only `keys` when the mapper left key fields empty, placed a value in the wrong field
        or swapped the parties. Each VLM value is accepted only by a rule: a tax id must pass its check digit and
        differ from the other party's id; a document number must be backed by an OCR block (exact, or one
        look-alike/clipped character away). Other values only fill fields that are empty."""
        from .v2_output_shape import object_shape as shape
        if not self.enabled or self.calls >= self.max_calls or not keys:
            for k in keys:
                self.flag((k,), V.get(rec, (k,)), 'key_field_unverified', reasons=sorted(reasons.get(k, ())))
            return
        sub = shape({k: schema['properties'][k] for k in keys})
        self.calls += 1; metrics.current().vlm_calls += 1
        started = time.monotonic()
        try:
            from PIL import Image
            import io
            with Image.open(io.BytesIO(self.page.image)) as im:
                im.thumbnail((1800, 1800)); buf = io.BytesIO(); im.save(buf, format='PNG')
            prompt = ('อ่านเฉพาะช่องที่ขอจากภาพเอกสารนี้ ทีละตัวอักษรตามที่พิมพ์ ห้ามเดา ถ้าไม่เห็นให้ null. '
                      'document number คือเลขที่ของเอกสารนี้ (เลขที่ / No. / Invoice No.) ไม่ใช่เลขที่ใบสั่งซื้อ เลขผู้เสียภาษี หรือที่อยู่. '
                      'ผู้ขายคือผู้ออกเอกสาร (หัวกระดาษ) ผู้ซื้อคือลูกค้า (นามผู้ซื้อ / Customer / Sold To). '
                      'Return ONLY these keys: ' + ', '.join(keys) + '. JSON schema: ' + json.dumps(sub, ensure_ascii=False))
            reply = json.loads(self.chat(os.getenv('V2_STRUCTURER', 'qwen3-vl:8b-instruct'), base64.b64encode(buf.getvalue()).decode(),
                                         [{'role': 'user', 'content': prompt}], sub, num_predict=1024))
            from .v2_output_shape import checked as fits
            fits(sub, reply)
        except (ValueError, TypeError, OSError, HTTPException) as exc:
            LOG.warning('v2 key-field read failed: %s', getattr(exc, 'detail', type(exc).__name__))
            reply = None
        finally:
            metrics.current().add('vlm', time.monotonic() - started)
        tax_final = {}
        if reply:
            vleaves = dict(V.leaves({k: reply[k] for k in keys}))
            for path, new in vleaves.items():
                old = V.get(rec, path)
                key = str(path[-1])
                if V.TAXID_KEY.search(key):
                    d = V.tax_id_digits(new) if isinstance(new, str) else None
                    if d and d not in tax_final.values() and d != V.tax_id_digits(old):
                        self.fix(rec, path, old, d if old is None or re.fullmatch(r'\d{13}', str(old) or '') else new,
                                 'key_field_reread_checksum_valid', 'vlm_candidate+rule')
                    tax_final[path] = V.tax_id_digits(V.get(rec, path))
                elif V.DOCNO_KEY.search(key):
                    if not isinstance(new, str) or not new.strip() or V.compact_id(new) == V.compact_id(old) or V.tax_id_digits(new):
                        continue
                    e = V.locate(new, self.page, self.layout.rows)
                    tokens = [t for b in self.page.blocks for t in re.findall(r'[^\s:：|]+', b.text)]
                    backed = e['status'] == 'exact' or any(V.pattern_fix(t, new) for t in tokens if abs(len(t) - len(new)) <= 1)
                    if backed:
                        self.fix(rec, path, old, new, 'key_field_reread_ocr_backed', 'vlm_candidate+rule')
                    else:
                        self.flag(path, old, 'document_number_unverified', vlm_candidate=new)
                elif old in (None, '') and new not in (None, ''):
                    self.fix(rec, path, old, new, 'key_field_filled_by_vlm', 'vlm_candidate')
        # Two parties must not end with one tax id: keep it on neither and ask for review.
        ids = {}
        for p, v in V.header_paths(rec):
            d = V.tax_id_digits(v) if V.TAXID_KEY.search(str(p[-1])) else None
            if d:
                ids.setdefault(d, []).append(p)
        for d, ps in ids.items():
            if len(ps) > 1:
                self.flag(ps[-1], d, 'same_tax_id_for_two_parties')
