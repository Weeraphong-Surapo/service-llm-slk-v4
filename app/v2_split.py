"""Long PDFs: process V2_PAGE_CHUNK pages at a time (default 20) and merge the parts into the answer a
single run would give. Each part goes through the unchanged pipeline, so memory stays bounded by the part
size (rendered pages and OCR are held per part), whatever the page count.

Page numbers in the merged metadata (corrections, routes, review, chunks, ...) are document page numbers.
Extracted records are concatenated as they are; their own fields are never touched.
"""
import os
import re

import pymupdf
from fastapi import HTTPException

# Metadata lists whose entries carry a 'page' key.
PAGED = ('corrections', 'description_audit', 'page_routes', 'review', 'vlm_reads', 'ocr', 'rotated_pages')
_FIELD_PAGE = re.compile(r'^page(\d+)\.')


def chunk_size():
    return max(1, int(os.getenv('V2_PAGE_CHUNK', '20')))


def max_pages():
    return max(1, int(os.getenv('V2_MAX_PAGES', '500')))


def parts(raw):
    """None when the input runs in one part (image, short or encrypted PDF), else [(offset, pdf bytes)]."""
    if not raw.startswith(b'%PDF-'):
        return None
    try:
        doc = pymupdf.open(stream=raw, filetype='pdf')
    except Exception:
        return None  # the pipeline reports the broken file as before
    with doc:
        if doc.needs_pass:
            return None
        total, size = len(doc), chunk_size()
        if total > max_pages():
            raise HTTPException(422, {'error': 'too_many_pages', 'pages': total, 'max_pages': max_pages()})
        if total <= size:
            return None
        out = []
        for start in range(0, total, size):
            part = pymupdf.open()
            try:
                part.insert_pdf(doc, from_page=start, to_page=min(start + size, total) - 1)
                out.append((start, part.tobytes(garbage=3, deflate=True)))
            finally:
                part.close()
        return out


def _shift(entries, offset):
    out = []
    for e in entries or []:
        if isinstance(e, dict):
            e = dict(e)
            if isinstance(e.get('page'), int):
                e['page'] += offset
            if isinstance(e.get('field'), str):
                e['field'] = _FIELD_PAGE.sub(lambda m: f'page{int(m.group(1)) + offset}.', e['field'])
        out.append(e)
    return out


def _is_env(r):
    return isinstance(r, dict) and 'description_audit' in r and 'result' in r


def _records(result):
    if _is_env(result):
        result = result['result']
    return result if isinstance(result, list) else [result]


def merge_json(results, offsets, boundary_review=None):
    """Merge shaped (prompt JSON) results: a plain record list, or the include_evidence envelope."""
    if not any(_is_env(r) for r in results):
        return [rec for r in results for rec in _records(r)]
    env = {'result': []}
    for r, off in zip(results, offsets):
        env['result'].extend(_records(r))
        for k, v in r.items():
            if k == 'result':
                continue
            if k in PAGED:
                env.setdefault(k, []).extend(_shift(v, off))
            elif k == 'ocr_verify' and isinstance(v, dict):
                ov = env.setdefault('ocr_verify', {'pages': 0, 'unavailable': None, 'rotated_pages': None})
                ov['pages'] += v.get('pages') or 0
                if v.get('unavailable'):
                    ov['unavailable'] = sorted(set(ov['unavailable'] or []) | set(v['unavailable']))
                if v.get('rotated_pages'):
                    ov['rotated_pages'] = (ov['rotated_pages'] or []) + _shift(v['rotated_pages'], off)
            elif k == 'review_required':
                env[k] = bool(env.get(k)) or bool(v)
            else:
                env.setdefault(k, v)
    if boundary_review:
        env.setdefault('review', []).extend(boundary_review)
        if 'review_required' in env:
            env['review_required'] = True
    return env


def boundary_balance(results, offsets):
    """Statement balance chain across part boundaries (inside a part the pipeline already checks it)."""
    from .v2_hybrid import _cross_page_balance
    review = []
    for i in range(1, len(results)):
        prev, cur = _records(results[i - 1]), _records(results[i])
        if not prev or not cur:
            continue
        found = []
        _cross_page_balance([prev[-1], cur[0]], found)
        review.extend(_shift(found, offsets[i] - 1))  # 'page2.' of the pair is document page offset+1
    return review


def merge_text(results, offsets, chunk_size_, overlap, seconds, raw_mode=False):
    from .v2_text import chunk
    pages, rotated = [], []
    for r, off in zip(results, offsets):
        pages.extend(_shift(r['pages'], off))
        rotated.extend(_shift(r.get('rotated_pages'), off))
    text = '\n\n'.join(p['text'] for p in pages if p['text'])
    out = {'mode': 'text', 'engine': results[0]['engine'], 'pages': pages, 'text': text,
           'chunks': chunk(pages, chunk_size_, overlap) if chunk_size_ and not raw_mode else [],
           'rotated_pages': rotated or None, 'chars': len(text), 'seconds': round(seconds, 2)}
    if raw_mode:
        from .v2_text import as_raw
        return as_raw(out)
    return out


def merge_custom(results, offsets, timing):
    """process_raw results (pydantic Result/CustomResult) -> one dict with document page numbers."""
    from fastapi.encoders import jsonable_encoder
    docs = []
    for r, off in zip(results, offsets):
        docs.extend(_shift(jsonable_encoder(r)['documents'], off))
    out = jsonable_encoder(results[0])
    out.update(documents=docs, page_count=len(docs), processing_time=timing)
    return out
