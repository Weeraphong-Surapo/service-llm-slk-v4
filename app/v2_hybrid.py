"""OCR-first extraction: OCR -> layout -> schema mapping -> validation -> VLM exceptions -> final JSON.

Selected with V2_PIPELINE=hybrid. The result has exactly the caller's schema, like the VLM path.
With include_evidence the envelope adds the OCR evidence, review list and corrections audit.
A page whose OCR is unusable (too few blocks, very low confidence) or whose mapping fails is read
by the existing full-page VLM path instead (V2_VLM_ENABLED=0 disables that and every crop read).
"""
import copy
import logging
import os
import re
import time

from fastapi import HTTPException

from . import v2_layout as L
from . import v2_metrics as metrics
from . import v2_validate as V
from .v2_exceptions import Handler, note
from .v2_mapper import map_page
from .v2_ocr import read_pages, provider
from .v2_output_shape import checked
from .v2_postcheck import valid_tax_id

LOG = logging.getLogger(__name__)


def _poor(page):
    min_blocks = int(os.getenv('V2_OCR_MIN_BLOCKS', '8'))
    min_conf = float(os.getenv('V2_OCR_PAGE_MIN_CONFIDENCE', '0.80'))
    conf = page.mean_confidence()
    return len(page.blocks) < min_blocks or (conf is not None and conf < min_conf)


def _party_ids(rec):
    """13-digit ids per party-looking object, so a re-read never returns the other side's id."""
    out = {}
    for path, v in V.leaves(rec):
        # A tax-id field, or a bare 13-digit value in the header; account numbers in table rows are not tax ids.
        named = V.TAXID_KEY.search(str(path[-1]))
        if not named and (any(isinstance(p, int) for p in path) or not re.fullmatch(r'\d{13}', v.strip() if isinstance(v, str) else '')):
            continue
        if isinstance(v, str) and len(re.sub(r'\D', '', v)) == 13 and re.fullmatch(r'[\d\s-]+', v.strip()):
            out[path] = re.sub(r'\D', '', v)
    return out


def validate_page(rec, page, layout, handler, schema=None):
    """Collect issues for one mapped page and let the handler re-read the flagged regions."""
    ev = V.evidence(rec, page, layout.rows)
    # 0. key fields the mapper left empty, put in the wrong field or swapped between the parties
    if schema is not None:
        reasons = {}
        for key, why, _ in (V.conflicts(rec) + V.suspicious_document_number(rec, ev, layout.rows) + V.swapped_parties(rec, ev, layout.rows)):
            reasons.setdefault(key, set()).add(why)
        for path, kind, _ in V.missing_keys(rec):
            reasons.setdefault(path[0], set()).add('missing_' + kind)
        if reasons:
            if any('parties_swapped' in r for r in reasons.values()):
                for k in list(reasons):
                    if 'parties_swapped' in reasons[k]:
                        V.put(rec, next(p for p, _ in V.header_paths(rec) if p[0] == k and V.TAXID_KEY.search(str(p[-1]))), None)
            handler.key_fields(rec, schema, sorted(reasons), reasons, ev)
            ev = V.evidence(rec, page, layout.rows)
    ids = _party_ids(rec)
    # 1. tax ids: checksum first
    for path, d in ids.items():
        if not valid_tax_id(d):
            other = next((x for p, x in ids.items() if p != path), '')
            handler.tax_id(rec, path, ev.get(path, {'blocks': [], 'confidence': None}), other)
    # 2. header identifiers with letters (document numbers): letters and digits OCR confuses
    for path, e in ev.items():
        v = V.get(rec, path)
        if any(isinstance(p, int) for p in path) or path in ids or not V.is_id_like(v) or not re.search(r'[A-Za-z]', v):
            continue
        if e['status'] != 'unsupported':
            handler.identifier(rec, path, e)
    # 3. amounts with weak OCR evidence. Small integers (row numbers, counts) are found in many blocks,
    #    so their evidence cannot be pinned to one region; an amount's usually can.
    for path, e in ev.items():
        v = V.get(rec, path)
        if not V._num(v) or e['status'] == 'unsupported' or len(e['blocks']) != 1 or not V.is_amount(v):
            continue
        if e['status'] == 'near' or (e['confidence'] is not None and e['confidence'] < handler.threshold):
            handler.number(rec, path, e)
    # 4. equations: totals, item rows, statement balances
    eq = V.summary_equation(rec)
    if eq and not eq[1]:
        paths = eq[0]
        handler.amounts(rec, paths, [ev.get(p, {'blocks': []}) for p in paths],
                        lambda n: V._close(n[0] + n[1], n[2]), 'summary_equation')
    for (key, i), row in V.item_rows(rec):
        r = V.item_equation(row)
        if r and not r[3]:
            paths = [(key, i, r[0]), (key, i, r[1]), (key, i, r[2])]
            handler.amounts(rec, paths, [ev.get(p, {'blocks': []}) for p in paths],
                            lambda n: abs(n[0] * n[1] - n[2]) <= max(0.011, abs(n[2]) * 0.0015), 'item_equation')
    for key, i, (deb, cre, bal, amt) in V.balance_breaks(rec):
        rows = rec[key]; row = rows[i]; prev = rows[i - 1].get(bal)
        cols = [c for c in (deb, cre, bal) if c and c in row]
        paths = [(key, i, c) for c in cols]
        def chain(n, cols=cols, prev=prev):
            vals = dict(zip(cols, n))
            return V._close(prev - (vals.get(deb) or 0) + (vals.get(cre) or 0), vals[bal]) if V._num(prev) else False
        if V._num(prev) and all(V._num(row.get(c)) or row.get(c) is None for c in cols):
            handler.amounts(rec, paths, [ev.get(p, {'blocks': []}) for p in paths],
                            lambda n, chain=chain: chain([x or 0 for x in n]), 'balance_chain')
        else:
            handler.flag((key, i, bal), row.get(bal), 'balance_chain_mismatch')
    # 5. values with no OCR evidence at all stay as mapped (the task may ask to derive them) but are listed
    for path, e in V.evidence(rec, page, layout.rows).items():
        v = V.get(rec, path)
        if e['status'] == 'unsupported' and ((V._num(v) and v != 0) or V.is_id_like(v)):
            handler.flag(path, v, 'no_ocr_evidence')
    return ev


def _cross_page_balance(results, review):
    """A statement continued on the next page must start from the previous page's last balance."""
    for n in range(1, len(results)):
        a, b = results[n - 1], results[n]
        for key, rows in (b.items() if isinstance(b, dict) else []):
            prev_rows = a.get(key) if isinstance(a, dict) else None
            if not (isinstance(rows, list) and rows and isinstance(prev_rows, list) and prev_rows):
                continue
            merged = {key: [prev_rows[-1]] + rows[:1]}
            if any(i == 1 for _, i, _ in V.balance_breaks(merged)):
                review.append({'field': f'page{n + 1}.{key}[0]', 'value': None, 'reason': 'balance_chain_breaks_across_pages'})


def extract_hybrid(raw, task, schema, chat, vlm_page, *, include_evidence=False):
    """vlm_page(png) -> record for one page through the existing full-page VLM path."""
    m = metrics.current(); m.pipeline = 'hybrid'; m.ocr_engine = provider().name
    results, corrections, review, audit, ocr_pages, routes = [], [], [], [], [], []
    prev_cols = None
    m.stage('preprocessing')
    pages = read_pages(raw)
    while True:
        m.stage('ocr_processing')
        started = time.monotonic()
        try:
            page = next(pages)
        except StopIteration:
            break
        finally:
            m.add('ocr', time.monotonic() - started)
        m.pages += 1; m.ocr_blocks += len(page.blocks)
        if page.source != m.ocr_engine:
            m.ocr_engine = page.source if m.ocr_engine in (None, 'paddleocr') and page.source == 'tesseract' else m.ocr_engine
        m.stage('layout_processing')
        with metrics.timed('layout'):
            layout = L.parse(page, prev_cols)
        prev_cols = layout.tables[-1].columns if layout.tables else None
        vlm_on = os.getenv('V2_VLM_ENABLED', '1') != '0'
        route = 'ocr'
        rec = None
        if _poor(page) and vlm_on:
            route = 'vlm_page_fallback:poor_ocr'
        else:
            try:
                image = None
                if os.getenv('V2_HYBRID_MAPPER', 'text') == 'image' and vlm_on:
                    # The mapper also sees the page (layout context); OCR text gives it exact characters.
                    import base64, io
                    from PIL import Image
                    with Image.open(io.BytesIO(page.image)) as im:
                        im.thumbnail((1800, 1800)); buf = io.BytesIO(); im.save(buf, format='PNG')
                    image = base64.b64encode(buf.getvalue()).decode()
                with metrics.timed('mapping'):
                    rec = map_page(layout.text(), task, schema, chat, image=image)
            except HTTPException as exc:
                if not vlm_on:
                    raise
                route = f'vlm_page_fallback:{exc.detail}'
        if rec is None:
            m.stage('vlm_fallback'); m.page_fallbacks += 1
            started = time.monotonic()
            env = vlm_page(page.image)
            m.add('vlm', time.monotonic() - started)
            rec = env['result'] if isinstance(env, dict) and 'description_audit' in env else env
            for c in (env.get('corrections') or []) if isinstance(env, dict) and 'description_audit' in env else []:
                corrections.extend({'page': page.page, **ch} for ch in c['changes'])
            routes.append({'page': page.page, 'route': route})
            results.append(rec)
            if include_evidence:
                ocr_pages.append(page.to_json())
            continue
        m.stage('validation')
        handler = Handler(page, layout, chat)
        started = time.monotonic()
        # Fix money-in/out columns from the balance first, so the balance chain below only re-reads real breaks.
        from .v2_postcheck import _statement_direction
        for key, rows_ in list(rec.items()):
            if isinstance(rows_, list) and rows_ and all(isinstance(x, dict) for x in rows_):
                corrections.extend({'page': page.page, **note(x['field'], x['from'], x['to'], x['reason'], 'rule')}
                                   for x in _statement_direction(rec, key, rows_))
        validate_page(rec, page, layout, handler, schema)
        m.add('validation', time.monotonic() - started)
        corrections.extend({'page': page.page, **c} for c in handler.corrections)
        review.extend({'page': page.page, **r} for r in handler.review)
        audit.extend({'page': page.page, **a} for a in handler.audit)
        routes.append({'page': page.page, 'route': route, 'vlm_calls': handler.calls, 'tables': len(layout.tables),
                       'ocr_source': page.source, 'ocr_confidence': None if page.mean_confidence() is None else round(page.mean_confidence(), 3)})
        results.append(checked(schema, rec))
        if include_evidence:
            ocr_pages.append(page.to_json())
    if not results:
        raise HTTPException(422, 'invalid_document')
    _cross_page_balance(results, review)
    if os.getenv('V2_POSTCHECK', '1') != '0':
        from .v2_postcheck import check
        for n, rec in enumerate(results, 1):
            before = copy.deepcopy(rec); notes = check(rec)
            if not notes:
                continue
            try:
                checked(schema, rec)
            except ValueError:
                results[n - 1] = before; continue
            corrections.extend({'page': n, **note(x['field'], x['from'], x['to'], x['reason'], 'rule')} for x in notes)
    m.corrections += len(corrections); m.review_fields += len(review)
    result = results[0] if len(results) == 1 else results
    if not include_evidence:
        return result
    envelope = {'result': result, 'description_audit': [], 'pipeline': 'hybrid', 'page_routes': routes,
                'review_required': bool(review), 'review': review, 'vlm_reads': audit, 'ocr': ocr_pages}
    if corrections:
        envelope['corrections'] = [{'page': n, 'changes': [{k: v for k, v in c.items() if k != 'page'} for c in corrections if c['page'] == n]}
                                   for n in sorted({c['page'] for c in corrections})]
    return envelope
