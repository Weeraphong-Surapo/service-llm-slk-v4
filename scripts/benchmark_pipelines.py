#!/usr/bin/env python3
"""Compare extraction pipelines on documents with ground truth.

  A  vlm      Qwen3-VL reads the page image and writes the JSON (current production path)
  B  ocr      PaddleOCR + layout + text-only mapping + rule validation, no VLM image reads
  C  hybrid   B plus VLM crop re-reads of flagged values and full-page VLM for unusable OCR
  D  hybrid   C, but the mapper gets the page image with the OCR text (V2_HYBRID_MAPPER=image)
  E  auto     A + OCR cross-check for invoices/receipts, OCR-first for statement schemas

Run inside the service image (GPU for PaddleOCR, network to Ollama):
  python scripts/benchmark_pipelines.py --manifest bench/manifest.json --variants A,B,C --workers 3 --out out.json

Manifest: a JSON list of documents. Paths are relative to the manifest file.
  {"id": "inv-01", "file": "docs/inv-01.pdf", "prompt": "prompts/invoice.txt", "doc_type": "tax_invoice",
   "layer": "scan" | "text", "variant": "clean" | "blur" | "skew" | "small" | ...,
   "truth": {"document_number": {"kind": "id", "value": "IV690230", "alt": []},
             "seller.tax_id": {"kind": "tax_id", "value": "0105550090936"},
             "summary.grand_total": {"kind": "amount", "value": 182970.0},
             "date": {"kind": "date", "value": "04/09/2569"},
             "items[*].amount": {"kind": "amount_list", "value": [120000.0, 51000.0]},
             "transactions": {"kind": "transactions", "value": [{"date": "08/01/25", "withdrawal": 200.0, "deposit": null, "balance": 6875.78}]}}}
Truth paths address the page result; for multi-page documents list fields (`items[*]`, `transactions`) are
concatenated across pages and scalar fields are read from the first page that has them.
Documents and their truth stay outside the repository (they hold customer data).
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

VARIANTS = {'A': {'V2_PIPELINE': 'vlm'}, 'B': {'V2_PIPELINE': 'hybrid', 'V2_VLM_ENABLED': '0'},
            'C': {'V2_PIPELINE': 'hybrid', 'V2_VLM_ENABLED': '1', 'V2_HYBRID_MAPPER': 'text'},
            # D: like C, but the mapper also sees the page image (a VLM call on every page).
            'D': {'V2_PIPELINE': 'hybrid', 'V2_VLM_ENABLED': '1', 'V2_HYBRID_MAPPER': 'image'},
            # E: A plus the OCR cross-check (V2_OCR_VERIFY=1); statement schemas go to the OCR-first path (auto).
            'E': {'V2_PIPELINE': 'auto', 'V2_VLM_ENABLED': '1', 'V2_HYBRID_MAPPER': 'text', 'V2_OCR_VERIFY': '1'}}
KEY_KINDS = {'id': 'document_number', 'tax_id': 'tax_id'}


# ---- scoring -------------------------------------------------------------------------
def edit(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def compact(s):
    return re.sub(r'[\s\-_/.:]', '', str(s or '')).upper()


def digits(s):
    return re.sub(r'\D', '', str(s or ''))


def ndate(s):
    m = re.search(r'(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})', str(s or ''))
    if not m:
        return None
    y = int(m[3]); y = y + 2500 if y < 100 and y > 40 else y + 2000 if y < 100 else y
    y = y - 543 if y > 2400 else y
    return (int(m[1]), int(m[2]), y)


def num(v):
    try:
        return round(float(str(v).replace(',', '')), 2)
    except (TypeError, ValueError):
        return None


def resolve(pages, path):
    """Values for a truth path: a scalar from the first page that has it, or a concatenated list for [*]."""
    def walk(node, parts):
        if not parts:
            return [node]
        p, rest = parts[0], parts[1:]
        if p == '*':
            return [x for item in (node if isinstance(node, list) else []) for x in walk(item, rest)]
        if isinstance(node, dict) and p in node:
            return walk(node[p], rest)
        return []
    parts = [x for x in re.split(r'\.|\[|\]', path) if x]
    if '*' in parts or path in ('transactions',):
        return [x for pg in pages for x in walk(pg, parts) for x in (x if isinstance(x, list) and '*' not in parts else [x])]
    for pg in pages:
        got = walk(pg, parts)
        if got and got[0] not in (None, ''):
            return got[0]
    return None


def score_field(kind, want, got, alt=()):
    """(correct, has_value, cer or None)"""
    if kind == 'id':
        goods = [compact(want)] + [compact(a) for a in alt]
        g = compact(got)
        return g in goods, bool(g), min(edit(g, x) / max(1, len(x)) for x in goods)
    if kind == 'tax_id':
        g = digits(got)
        return g == digits(want), bool(g), edit(g, digits(want)) / 13
    if kind == 'amount':
        g = num(got)
        return g is not None and abs(g - float(want)) < 0.011, g is not None, None
    if kind == 'date':
        return ndate(got) == ndate(want) and ndate(want) is not None, got not in (None, ''), None
    if kind == 'text':
        g = str(got or ''); w = str(want)
        return compact(g) == compact(w), bool(g), edit(compact(g), compact(w)) / max(1, len(compact(w)))
    if kind == 'amount_list':
        # An empty amount and 0.00 both mean "no charge" (free rows), as in the original truth scripts.
        g = [num(x) or 0.0 for x in (got or [])]
        return g == [round(float(x or 0), 2) for x in want], bool(g), None
    raise ValueError(kind)


def score_transactions(want, got):
    """Per-transaction exact match of date and amounts, aligned by position."""
    rows = [r for r in (got or []) if isinstance(r, dict)]
    ok = 0; amounts_ok = amounts = 0
    for i, w in enumerate(want):
        r = rows[i] if i < len(rows) else {}
        def pick(pattern):
            k = next((k for k in r if re.search(pattern, k, re.I)), None)
            return r.get(k) if k else None
        got_vals = {'withdrawal': pick(r'withdraw|debit|ถอน'), 'deposit': pick(r'deposit|credit|ฝาก'), 'balance': pick(r'balance|คงเหลือ')}
        good = ndate(pick(r'date|วันที่')) == ndate(w.get('date')) if w.get('date') else True
        for k in ('withdrawal', 'deposit', 'balance'):
            wv = w.get(k); gv = num(got_vals[k])
            match = (wv in (None, 0) and gv in (None, 0)) or (wv is not None and gv is not None and abs(gv - wv) < 0.011)
            amounts += 1; amounts_ok += match; good = good and match
        ok += good
    return ok, len(want), amounts_ok, amounts, len(rows)


# ---- running -------------------------------------------------------------------------
class VramSampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True); self.peak = None; self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            try:
                out = subprocess.run(['nvidia-smi', '--query-gpu=memory.used', '--format=csv,noheader,nounits'],
                                     capture_output=True, text=True, timeout=2).stdout.split()
                if out:
                    self.peak = max(self.peak or 0, int(out[0]))
            except (OSError, subprocess.SubprocessError, ValueError):
                return
            self.stop.wait(0.5)


def run_variant(name, docs, base, workers):
    from app import invoice_v2 as v
    from app import v2_metrics
    for k in ('V2_OCR_VERIFY', 'V2_HYBRID_MAPPER'):
        os.environ.pop(k, None)
    for k, val in VARIANTS[name].items():
        os.environ[k] = val
    if name != 'A':
        from app.v2_ocr import warm
        warm()

    def one(doc):
        raw = (base / doc['file']).read_bytes()
        prompt = (base / doc['prompt']).read_text().strip()
        m = v2_metrics.begin(); t = time.monotonic()
        try:
            out = v.run_extract(raw, {'prompt': prompt, 'speed': 'fast', 'include_evidence': True})
            res = out['result'] if isinstance(out, dict) and 'description_audit' in out else out
            err = None
        except Exception as exc:  # a failed document scores zero, it does not stop the run
            res, out, err = None, None, f'{type(exc).__name__}: {getattr(exc, "detail", exc)}'
        secs = time.monotonic() - t
        md = m.as_dict(); v2_metrics.end()
        pages = res if isinstance(res, list) else [res] if res is not None else []
        return {'id': doc['id'], 'seconds': secs, 'pages': max(1, len(pages)), 'error': err, 'metrics': md,
                'review': (out or {}).get('review') if isinstance(out, dict) else None,
                'corrections': (out or {}).get('corrections') if isinstance(out, dict) else None, 'result': res}
    sampler = VramSampler(); sampler.start(); t = time.monotonic()
    with ThreadPoolExecutor(workers) as ex:
        runs = list(ex.map(one, docs))
    wall = time.monotonic() - t; sampler.stop.set()
    return runs, wall, sampler.peak


def evaluate(docs, runs):
    by_id = {r['id']: r for r in runs}
    rows = []
    for doc in docs:
        r = by_id[doc['id']]
        pages = r['result'] if isinstance(r['result'], list) else [r['result']] if r['result'] is not None else []
        for path, spec in doc['truth'].items():
            kind = spec['kind']
            if kind == 'transactions':
                got = resolve(pages, path)
                ok, n, aok, an, gotn = score_transactions(spec['value'], got)
                rows.append(dict(doc=doc, field=path, kind=kind, ok=ok, n=n, amounts_ok=aok, amounts=an, rows_got=gotn))
                continue
            got = resolve(pages, path)
            ok, has, cer = score_field(kind, spec['value'], got, spec.get('alt', ()))
            rows.append(dict(doc=doc, field=path, kind=kind, ok=int(ok), n=1, has=has, cer=cer))
    return rows


def summarise(rows, runs, wall, peak, docs):
    def acc(sel):
        n = sum(r['n'] for r in sel); return (sum(r['ok'] for r in sel), n)
    out = {}
    fields = [r for r in rows if r['kind'] != 'transactions']
    out['field_exact'] = acc(fields)
    out['silent_wrong'] = sum(1 for r in fields if not r['ok'] and r.get('has'))
    for label, pred in (('invoice_number', lambda r: r['kind'] == 'id'), ('tax_id', lambda r: r['kind'] == 'tax_id'),
                        ('amounts', lambda r: r['kind'] in ('amount', 'amount_list')), ('dates', lambda r: r['kind'] == 'date')):
        out[label] = acc([r for r in fields if pred(r)])
    cers = [r['cer'] for r in fields if r.get('cer') is not None]
    out['cer_key_fields'] = round(sum(cers) / len(cers), 4) if cers else None
    tx = [r for r in rows if r['kind'] == 'transactions']
    if tx:
        out['transaction_exact'] = (sum(r['ok'] for r in tx), sum(r['n'] for r in tx))
        out['transaction_amounts'] = (sum(r['amounts_ok'] for r in tx), sum(r['amounts'] for r in tx))
    for group in ('doc_type', 'layer', 'variant'):
        out['by_' + group] = {}
        for val in sorted({d.get(group, '-') for d in docs}):
            sel = [r for r in rows if r['doc'].get(group, '-') == val]
            out['by_' + group][val] = acc(sel)
    per_page = sorted(r['seconds'] / r['pages'] for r in runs)
    pages = sum(r['pages'] for r in runs)
    out['pages'] = pages
    out['errors'] = sum(1 for r in runs if r['error'])
    out['p50_s_per_page'] = round(statistics.median(per_page), 2)
    out['p95_s_per_page'] = round(per_page[min(len(per_page) - 1, int(len(per_page) * 0.95))], 2)
    out['pages_per_min'] = round(pages / wall * 60, 2)
    out['peak_vram_mb'] = peak
    out['vlm_calls_per_doc'] = round(sum(r['metrics'].get('vlm_calls') or 0 for r in runs) / len(runs), 2)
    out['page_fallbacks'] = sum(r['metrics'].get('page_fallbacks') or 0 for r in runs)
    out['review_fields'] = sum(r['metrics'].get('review_fields') or 0 for r in runs)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--variants', default='A,B,C')
    ap.add_argument('--workers', type=int, default=3)
    ap.add_argument('--only', help='regex on document id')
    ap.add_argument('--out')
    a = ap.parse_args(argv)
    path = Path(a.manifest); base = path.parent
    docs = json.loads(path.read_text())
    if a.only:
        docs = [d for d in docs if re.search(a.only, d['id'])]
    report = {}
    for name in a.variants.split(','):
        runs, wall, peak = run_variant(name, docs, base, a.workers)
        rows = evaluate(docs, runs)
        s = summarise(rows, runs, wall, peak, docs)
        report[name] = {'summary': s, 'runs': [{k: r[k] for k in ('id', 'seconds', 'pages', 'error', 'metrics', 'review', 'corrections', 'result')} for r in runs],
                        'misses': [{'id': r['doc']['id'], 'field': r['field'], 'ok': r['ok'], 'n': r['n']} for r in rows if r['ok'] < r['n']]}
        print(name, json.dumps(s, ensure_ascii=False), flush=True)
    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
