"""mode=text: the document's text in reading order, page by page, plus chunks ready for a vector store.

Engines (per request, `text_engine`):
* ocr  (default) - the PDF text layer when it is usable, otherwise PaddleOCR. ~1 s per page.
* vlm  - the vision model transcribes each scanned page (better Thai, tables as Markdown). ~15-30 s per page.
         Pages with a usable text layer still use it. A page the model cannot finish falls back to OCR.

Sideways pages are turned upright first. Chunks never cross a page, so each carries its page number
for citations; they break at line ends, with an overlap of whole lines.
"""
import base64
import hashlib
import logging
import os
import re
import time

from .v2_layout import group_rows

LOG = logging.getLogger(__name__)
VLM_PROMPT = ('ถอดข้อความทั้งหมดในภาพนี้ตามที่พิมพ์จริง เรียงตามลำดับการอ่านจากบนลงล่าง ซ้ายไปขวา '
              'คงภาษาไทยและภาษาอังกฤษตามต้นฉบับ ตัวเลข วันที่ และรหัสต้องตรงทุกตัวอักษร '
              'ตารางให้เขียนเป็น Markdown table หนึ่งแถวต่อหนึ่งรายการ ห้ามสรุป ห้ามแปล ห้ามเดาข้อความที่อ่านไม่ออก '
              'ตอบเฉพาะข้อความที่ถอดได้')


def page_text(page):
    """Reading-order lines of an OCR page: blocks on one visual row joined left to right."""
    lines = []
    # Specks and stamp fragments: tiny low-confidence blocks ("9", "ะล") carry no text worth indexing.
    blocks = [b for b in page.blocks if not (len(b.text.strip()) <= 3 and b.confidence is not None and b.confidence < 0.8)]
    for r in group_rows(blocks):
        parts, last = [], None
        for b in r.blocks:
            gap = (b.bbox[0] - last) if last is not None else 0
            h = max(1.0, b.bbox[3] - b.bbox[1])
            parts.append(('    ' if gap > 3 * h else ' ') + b.text if parts else b.text)
            last = b.bbox[2]
        lines.append(''.join(parts).strip())
    return '\n'.join(l for l in lines if l)


def _clean_vlm(text):
    t = (text or '').strip()
    t = re.sub(r'^```[a-zA-Z]*\s*\n|\n```\s*$', '', t)
    return re.sub(r'\n{3,}', '\n\n', t).strip()


def chunk(pages, size, overlap):
    """[{index, page, text, start, end}] per page; break at line ends, overlap whole lines (<= overlap chars)."""
    out = []
    for p in pages:
        text = p['text']
        if not text:
            continue
        lines, pos = [], 0
        for line in text.split('\n'):
            lines.append((pos, line)); pos += len(line) + 1
        i = 0
        while i < len(lines):
            j, length = i, 0
            while j < len(lines) and (j == i or length + len(lines[j][1]) + 1 <= size):
                length += len(lines[j][1]) + 1; j += 1
            start, end = lines[i][0], lines[j - 1][0] + len(lines[j - 1][1])
            body = text[start:end]
            while len(body) > size:  # one very long line: split it at a space
                cut = body.rfind(' ', 0, size)
                cut = cut if cut > size // 2 else size
                out.append({'page': p['page'], 'text': body[:cut].strip(), 'start': start, 'end': start + cut})
                start += cut; body = text[start:end]
            if body.strip():
                out.append({'page': p['page'], 'text': body.strip(), 'start': start, 'end': end})
            if j >= len(lines):
                break
            back, k = 0, j
            while k - 1 > i and back + len(lines[k - 1][1]) + 1 <= overlap:
                back += len(lines[k - 1][1]) + 1; k -= 1
            i = k
    for n, c in enumerate(out):
        c['index'] = n
        c['id'] = hashlib.sha1(f"{c['page']}:{c['start']}:{c['text']}".encode()).hexdigest()[:16]
    return out


def extract_text(raw, engine='ocr', chunk_size=1000, chunk_overlap=150, chat=None, metrics=None, thai_fix=True, raw_mode=False):
    from .v2_ocr import read_pages, upright
    started = time.monotonic()
    raw, turned = upright(raw)
    pages = []
    model = os.getenv('V2_TEXT_VLM', os.getenv('V2_STRUCTURER', 'qwen3-vl:8b-instruct'))
    for page in read_pages(raw):
        conf = [b.confidence for b in page.blocks if b.confidence is not None]
        entry = {'page': page.page, 'source': page.source, 'text': page_text(page),
                 'confidence': round(sum(conf) / len(conf), 3) if conf and page.source != 'text_layer' else None,
                 'warnings': list(page.warnings)}
        if engine == 'vlm' and page.source != 'text_layer' and chat is not None:
            t = time.monotonic()
            try:
                got = _clean_vlm(chat(model, base64.b64encode(page.image).decode('ascii'), [{'role': 'user', 'content': VLM_PROMPT}],
                                      extended=True))
                if got:
                    entry.update(text=got, source='vlm', confidence=None)
                else:
                    entry['warnings'].append('vlm_empty_used_ocr')
            except Exception as exc:  # the OCR text stands when the model cannot finish the page
                LOG.warning('v2 text vlm page %d failed: %s', page.page, getattr(exc, 'detail', type(exc).__name__))
                entry['warnings'].append('vlm_failed_used_ocr')
            finally:
                if metrics is not None:
                    metrics.add('vlm', time.monotonic() - t); metrics.vlm_calls += 1
        if thai_fix and entry['text'] and entry['source'] != 'text_layer':
            entry['text'], fixes = _thai(entry['text'])
            if fixes:
                entry['spelling_fixes'] = len(fixes)
        if not entry['text']:
            entry['warnings'].append('no_text_detected')
        pages.append(entry)
        if metrics is not None:
            metrics.pages += 1; metrics.ocr_blocks += len(page.blocks)
    for p in pages:
        if not p['warnings']:
            p.pop('warnings')
    text = '\n\n'.join(p['text'] for p in pages if p['text'])
    out = {'mode': 'text', 'engine': engine, 'pages': pages, 'text': text,
           'chunks': chunk(pages, chunk_size, chunk_overlap) if chunk_size and not raw_mode else [],
           'rotated_pages': [{'page': n, 'degrees': d} for n, d in turned] or None,
           'chars': len(text), 'seconds': round(time.monotonic() - started, 2)}
    return as_raw(out) if raw_mode else out


def as_raw(out):
    """mode=raw_text: the same reading as mode=text without chunks, for callers that do not index into a vector store."""
    out = dict(out, mode='raw_text')
    out.pop('chunks', None)
    return out


def _thai(text):
    """Dictionary spelling repair (app.v2_thai). A PDF text layer is what the file says, so it is left alone."""
    if os.getenv('V2_THAI_FIX', '1') == '0':
        return text, []
    try:
        from .v2_thai import fix_text
        return fix_text(text)
    except Exception:  # the unrepaired text stands
        LOG.warning('thai spelling repair skipped', exc_info=True)
        return text, []
