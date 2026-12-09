# OCR-first hybrid pipeline (`V2_PIPELINE=hybrid`)

The extract API (`POST /api/v2/extract`, `GET /api/v2/extract/{job_id}`) can read documents in two ways.
The API, API keys, queue, history and the shape of `result` are the same for both.

| `V2_PIPELINE` | How a page is read |
|---|---|
| `vlm` (default) | Qwen3-VL reads the page image and writes the caller's JSON directly. |
| `hybrid` | PaddleOCR reads the page, a layout parser rebuilds rows and tables, Qwen3-VL maps the OCR **text** (no image) to the caller's JSON, rules check every value against the OCR, and Qwen3-VL reads **crops** of only the values the rules flag. |

| `auto` | `hybrid` for statement schemas (an array with a balance column next to money-in/out or amount columns), `vlm` for everything else. |

`V2_OCR_VERIFY=1` adds an independent PaddleOCR read to the `vlm` path (`app/v2_verify.py`): OCR runs in
parallel with the VLM, and a VLM value is replaced only when the OCR text proves another value (tax id
with a valid check digit on the matching side; document number from look-alike characters or from
under its label; item amounts that are not on the page when the other rows add up to the total).

**Production setting (chosen by the benchmark below): `V2_PIPELINE=auto`, `V2_OCR_VERIFY=1`.**

## Stages

```
file ─▶ preprocessing ─▶ OCR ─▶ layout ─▶ schema mapping ─▶ validation ─▶ VLM exceptions ─▶ postcheck ─▶ result
         (render/ text    (Paddle /  (rows, columns,  (text-only LLM,  (evidence,     (crop re-reads,   (existing
          layer check)    text layer) tables, zones)   caller schema)   checksums,     rule decides)     rules)
                                                                        equations)
```

| Module | Role | Knows field names? |
|---|---|---|
| `app/v2_ocr.py` | `OCRPage` / `OCRBlock` (text, pixel bbox, confidence, source). Text-layer PDFs use embedded words; scans use PaddleOCR PP-OCRv5; Tesseract is the fallback. Keeps the original render for crops. Deskews pages tilted ≥ 0.6°. | No |
| `app/v2_layout.py` | Rows by vertical centre, table header detection from common column words (Thai/English), columns from header x-ranges (normalised 0..1), wrapped lines joined to their record, header/table/footer zones, table continuation on the next page. | No |
| `app/v2_mapper.py` | One text-only model call for the header fields and one per array field, with the caller's task and schema. The model never sees the image. | Only the caller's schema |
| `app/v2_validate.py` | Evidence for every value (exact / near / unsupported, block ids, lowest confidence); tax-id checksum; total + VAT = grand total; qty × price = amount; statement balance chain; character-class rules for document numbers. | Standard names only to choose which checks apply |
| `app/v2_exceptions.py` | Crops the flagged region (+ neighbouring OCR text, never the value itself), asks Qwen3-VL for up to 3 candidate readings, and lets a rule accept or reject them. | No |
| `app/v2_hybrid.py` | Orchestration, page-level fallback, review list, audit envelope. | No |
| `app/v2_metrics.py` | Per-job stage and timing counters (no document text). | No |

### When the VLM is called

Never for every page. Per page, at most `V2_VLM_MAX_CALLS` crop reads, only for:

* a 13-digit tax id that fails the check digit (accepted only if a candidate passes the checksum and is not the other party's id);
* a header code with letters, e.g. a document number (accepted only if the candidate differs by look-alike characters and is the valid class at each position: letters in the alphabetic prefix, digits in digit runs; or restores a clipped leading letter);
* an amount whose OCR evidence is noisy or below `V2_OCR_CONFIDENCE_THRESHOLD` (accepted only if that OCR evidence is weak and the digits are within 2 edits);
* total + VAT ≠ grand total, qty × price ≠ amount, or a broken balance chain (accepted only if exactly one weakly evidenced value changes and the equation then holds).

A page whose OCR is unusable (fewer than `V2_OCR_MIN_BLOCKS` blocks or mean confidence below
`V2_OCR_PAGE_MIN_CONFIDENCE`, typical for thermal receipts), or whose mapping fails, is read by the
existing full-page VLM path. `V2_VLM_ENABLED=0` turns off every image read.

The VLM returns candidates only. It never writes the result.

### Review instead of guessing

A value the rules cannot prove keeps the value that was read and is listed in `review`. Values with
no OCR evidence at all (for example values the caller's task asks to derive) are listed as
`no_ocr_evidence`; they are not removed.

## Response

Without `include_evidence` the job result is the caller's JSON, as before.

The status response gains two optional fields:

* `stage` while running: `preprocessing`, `ocr_processing`, `layout_processing`, `validation`, `vlm_fallback`;
* `review_required` (bool) on completed hybrid jobs. `status` keeps the existing values.

With `include_evidence=true` the envelope also has:

| Key | Content |
|---|---|
| `result` | the caller's JSON |
| `pipeline` | `hybrid` |
| `page_routes` | per page: `ocr` or `vlm_page_fallback:<reason>`, VLM calls, OCR source and mean confidence |
| `review_required`, `review` | fields to check: `field`, `value`, `reason`, sometimes `vlm_candidate` |
| `corrections` | per page `changes`: `field`, `from`, `to`, `reason` (existing keys) plus `original_value`, `corrected_value`, `source` (`rule` or `vlm_candidate+rule`) |
| `vlm_reads` | each crop read of a code: OCR value and VLM reading |
| `ocr` | per page: blocks with `id`, `text`, `bbox` (pixels), `bbox_norm` (0..1), `confidence`, `source` |

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `V2_PIPELINE` | `vlm` | `vlm` or `hybrid` |
| `V2_VLM_CONCURRENCY` | `1` | concurrent Ollama calls from this service (vision and text). Keep ≤ `OLLAMA_NUM_PARALLEL`. Production uses 3. |
| `V2_VLM_ENABLED` | `1` | `0`: no VLM image reads in `hybrid` |
| `V2_VLM_MAX_CALLS` | `6` | crop reads per page |
| `V2_VLM_CROP_MAX_TOKENS` | `384` | answer cap for one crop read |
| `V2_OCR_ENGINE` | `paddleocr` | `paddleocr` or `tesseract` |
| `V2_OCR_DEVICE` | `gpu:0` | `gpu:0` / `cuda` or `cpu` |
| `V2_OCR_CONCURRENCY` | `1` | concurrent PaddleOCR calls (one predictor per process) |
| `V2_OCR_BATCH_SIZE` | `8` | text lines per recognition batch (8 is 2× faster than 1 on the RTX 5060 Ti) |
| `V2_OCR_DPI` | `300` | render resolution; lowered automatically above 14 MP |
| `V2_OCR_DET_MAX_SIDE` | `1600` | detector input long side; recognition crops stay at full resolution |
| `V2_OCR_DET_MODEL` / `V2_OCR_REC_MODEL` | `PP-OCRv5_mobile_det` / `th_PP-OCRv5_mobile_rec` | Paddle model names |
| `V2_OCR_CONFIDENCE_THRESHOLD` | `0.85` | block confidence below which an amount is re-read |
| `V2_OCR_PAGE_MIN_CONFIDENCE` | `0.80` | page mean confidence below which the page goes to the full-page VLM |
| `V2_OCR_MIN_BLOCKS` | `8` | fewer blocks than this: full-page VLM |
| `V2_OCR_DESKEW_MIN_DEGREES` | `0.6` | deskew threshold |

The `V2_` prefix keeps these apart from the `VLM_*`/`OCR_*` variables of the v3 app that shares the `.env`.

## Installing PaddleOCR on GPU

The service image already contains `paddlepaddle-gpu==3.3.1` (CUDA 12.9 wheel from
`paddlepaddle.org.cn/packages/stable/cu129`) and `paddleocr==3.7.0`. It runs on the RTX 5060 Ti
(Blackwell, compute capability 12.0) with driver 595 / CUDA 13.2. Nothing else needs installing.

`Dockerfile.invoice-v2` downloads the two models with pinned SHA-256 and sets
`PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True`, so nothing is downloaded at runtime.
`docker-compose.yml` reserves the GPU for `ocr-api` and raises its memory limit to 6 GB.

Measured: 0.15–0.3 s per page after warm-up, about 1.1 GB of VRAM, loaded once per process at start.

The server detector (`PP-OCRv5_server_det`) ran out of GPU memory next to Qwen3-VL and found no more
key values than the mobile detector; it is not used.

## Testing

```
docker run --rm --user root --entrypoint sh -v $PWD:/src -w /src ocr-engine-service:<tag> \
  -c "pip install -q pytest httpx; python -m pytest -p no:cacheprovider tests/test_invoice_v2.py tests/test_v2_*.py"
```

New tests: `tests/test_v2_ocr_layout.py` (providers, text layer, deskew, crops, rows, columns,
wrapped rows, page continuation), `tests/test_v2_validate_exceptions.py` (evidence, rules, VLM
decisions, budget, switch), `tests/test_v2_hybrid.py` (end to end with fake OCR and model).

## Benchmark

`scripts/benchmark_pipelines.py` runs variants A (vlm), B (hybrid without VLM image reads) and
C (hybrid) on a manifest of documents with ground truth and reports field exact match, document
number / tax id / amount / date accuracy, CER on key fields, transaction exact match, p50/p95 seconds
per page, pages per minute, peak VRAM and VLM calls per document, split by document type, scan/text
layer and degradation. Documents and truth are kept outside the repository.

### Results (RTX 5060 Ti 16 GB, 3 concurrent jobs, Qwen3-VL 8B q8_0 KV cache)

Set 1: 85 scanned invoices and receipts with ground truth, 665 fields (40 real pages: tax invoices,
receipts, thermal fuel receipts; plus blurred, 2.5° skewed and 45 % downscaled copies of 15 of them).

| Variant | Fields correct | Wrong but non-empty | Doc number | Tax id | Amounts | CER key fields | s/page p50 / p95 | Pages/min |
|---|---|---|---|---|---|---|---|---|
| A vlm (before) | 618 (92.9 %) | 31 | 70/84 | 149/168 | 315/329 | 0.106 | 20.0 / 34.4 | 8.3 |
| B OCR only | 570 (85.7 %) | 65 | 52/84 | 133/168 | 304/329 | 0.202 | 10.7 / 18.0 | 15.1 |
| C hybrid | 606 (91.1 %) | 45 | 71/84 | 145/168 | 308/329 | 0.110 | 19.2 / 35.5 | 8.4 |
| D hybrid, mapper sees image | 618 (92.9 %) | 38 | 65/84 | 152/168 | 317/329 | 0.103 | 31.1 / 56.8 | 5.6 |
| E auto + OCR verify (first release) | 636 (95.6 %) | 19 | 75/84 | 159/168 | 319/329 | 0.058 | 21.0 / 36.3 | 7.9 |
| **E + crop re-reads (current)** | **642 (96.5 %)** | **17** | **75/84** | **163/168** | **320/329** | **0.042** | 21.5 / 35.6 | 7.9 |

Current E by image quality: clean 293/305, blur 119/120, skew 113/120, small 117/120.
Current E by type: tax invoice 584/599, receipt 30/33, fuel receipt 28/33.

The current release adds, on the vlm path: the second printed tax id goes to the empty party when the
issuer's id is printed above it; the buyer's id is moved out of the seller field when OCR shows it under
the buyer label; and at most `V2_VERIFY_MAX_CROPS` (2) crop re-reads per page for a faint tax id
(accepted with a valid check digit) and a clipped first letter of a document number
(`V2_VERIFY_CROPS=0` turns the crop reads off). 0.07 crop reads per document on the benchmark.
PaddleOCR returns its cached GPU memory after each page, so the RAG model loads fully on the GPU.

Set 2: bank statements and text-layer PDFs (16 documents, 104 fields, 197 transactions).

| Variant | Thai statements SCB + KTB (73 rows + 4 header fields) | English statement, 3 pages (62 rows × 2 layers + 4 fields) | Synthetic Thai invoices, text + scan (96 fields) |
|---|---|---|---|
| A vlm (before) | 43/77 (KTB: no rows returned) | 126/128 | 96/96 |
| C hybrid | 77/77 | 128/128 | 96/96 |
| **E auto** | **77/77** | **128/128** | **96/96** |

Transactions exact (date, withdrawal, deposit, balance): A 162/197 → E 197/197.
Statement rows are scored per transaction; truth was transcribed from the page images and every
row satisfies the balance chain.

Peak VRAM during the runs: 11.3 GB (Qwen3-VL + PaddleOCR; the RAG models were idle).

Not covered: real (non-synthetic) English statements and real text-layer PDFs were not available;
the text-layer and English statement documents are generated (Sarabun font, random amounts with a
consistent balance chain). Thai text layers produced by common PDF tools put tone marks in spacing
or private-use code points; such pages are detected and OCR'd instead of trusted.

Remaining errors (23 fields): four fuel receipts whose document number starts with "ต" (the letter is
printed so faintly that OCR reads ค/แ/K and the VLM reads 4 or 0 even on a 4x crop; no rule can tell),
three thermal receipts whose buyer tax id is unreadable, one invoice whose printed totals the VLM
misreads and OCR does not see cleanly, free-of-charge rows on two skewed/blurred copies, and two codes
the VLM and OCR read the same wrong way (T12607, TV690230 on a downscaled copy).
