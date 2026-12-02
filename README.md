# OCR Engine Service — Phase 1

Standalone FastAPI + PaddleOCR service for Thai/English PDF, JPEG, and PNG documents. GPU is the production target; a separate CPU Compose profile is provided for functional OCR testing.

Implemented now:

- PP-OCRv5 mobile detection and Thai/English recognition
- One model instance loaded during startup
- PDF rendering one page at a time with page/pixel/upload limits
- Normalized Pydantic output: text, confidence, quadrilateral boxes, warnings
- GPU/model diagnostics and model listing
- Docker Compose declaration for one NVIDIA GPU
- Separate CPU Dockerfile/Compose for OCR functional testing without NVIDIA

Intentionally deferred: Redis/async job endpoints, retries/DLQ/cancellation, PP-StructureV3/tables, VLM, business rules, authentication, Qdrant, and Excel.

## API

- `GET /api/v1/health`
- `GET /api/v1/health/gpu`
- `GET /api/v1/models`
- `POST /api/v1/ocr` (`multipart/form-data`: `file`, optional `document_type` and `prompt`; query `response_type=json|text`, `schema=raw_ocr|tax_invoice_v1`)
- Swagger: `GET /docs`

Example:

```bash
curl -F 'file=@thai-invoice.pdf' \
  -F 'document_type=tax_invoice' \
  http://localhost:8000/api/v1/ocr
```

JSON is the default and includes `response_type: "json"`, a selected `schema`, and a typed `structured_data` envelope. Supported schemas are `raw_ocr` and `tax_invoice_v1`. `raw_ocr` returns page blocks and bounding boxes; `tax_invoice_v1` returns a simplified response with combined `extracted_text` and no bounding boxes. Its `structured_data` is populated by the rule-based tax invoice extractor when evidence is available; missing or conflicting values remain `null` with warnings. For plain text output:

The optional multipart `prompt` is accepted and returned in the response. The deterministic extractor uses the selected schema and does not execute arbitrary LLM instructions unless the optional LLM provider is enabled. For multi-page PDFs, `tax_invoice_v1` extracts each page independently and returns `document_count` plus a `documents` array; this prevents seller/buyer/items from different invoices being merged.

## Optional downstream LLM extraction

LLM extraction is disabled by default. When enabled, the service sends OCR text (not the source image) plus the prompt and `tax_invoice_v1` schema to an OpenAI-compatible endpoint such as Ollama with `qwen2.5:7b`. The LLM result is validated with `TaxInvoiceData`; if the endpoint is unavailable or returns invalid JSON, the API keeps the rule-based result and adds `llm_extraction_failed_using_rules`.

```env
LLM_ENABLED=true
LLM_BASE_URL=http://host.docker.internal:11434/v1
LLM_MODEL=qwen2.5:7b
LLM_TIMEOUT_SECONDS=30
```

Only requests with both `schema=tax_invoice_v1` and a `prompt` invoke the LLM. `raw_ocr` requests never invoke it. Keep OCR and LLM concurrency at one on a 16 GB GPU until measured; this repository does not automatically deploy Ollama or download a model. When Ollama runs on the Docker host, use `http://host.docker.internal:11434/v1` and the Compose `extra_hosts` mapping; when Ollama is a separate Compose service, use `http://ollama:11434/v1` instead.

The GPU Compose deployment uses the prebuilt local image `ocr-engine-service:phase1`; it does not build during a normal Coolify runtime deploy. Build/tag this image separately when application code changes, and keep Docker/BuildKit layer cache enabled so the large Paddle GPU layer is reused. This avoids downloading the 2.87 GB Paddle wheel on every deploy.

```bash
curl -X POST \
  -F 'file=@thai-invoice.pdf' \
  -F 'document_type=tax_invoice' \
  'http://localhost:8000/api/v1/ocr?response_type=text&schema=raw_ocr'
```

Text responses use `Content-Type: text/plain` and the `X-Response-Type: text` header.

## Target deployment

Prerequisites: Ubuntu x86_64, RTX 5060 Ti, NVIDIA driver >= 575.51.03, Docker, NVIDIA Container Toolkit.

```bash
cp .env.example .env
docker compose build
docker compose up -d
curl http://localhost:8002/api/v1/health
curl http://localhost:8002/api/v1/health/gpu
```

The GPU Compose default host port is `8002` and maps to container port `8000`. In Coolify, configure the domain to the `ocr-api` service/container port `8000`; if Coolify requires the published host port, use `8002`. First startup downloads official models into the persistent `paddle-model-cache` volume and can take several minutes. Keep Uvicorn at one worker to avoid loading duplicate models.

Run the target checks in `scripts/verify_gpu.sh`, then test a real Thai image and PDF. See `docs/phase-1-architecture.md` for compatibility rationale and acceptance gates.

## CPU-only test deployment

The GPU deployment remains unchanged. For a CPU-only functional test on an x86_64 Linux server:

```bash
docker compose -f docker-compose.cpu.yml build
docker compose -f docker-compose.cpu.yml up -d
curl http://localhost:8001/api/v1/health
curl http://localhost:8001/api/v1/health/gpu
```

The CPU image installs `paddlepaddle==3.3.0`, does not request NVIDIA GPUs, and stores downloaded models in a separate volume. It can verify real OCR output but must not be used as evidence for GPU throughput, VRAM, or the 50-user production target. CPU OCR is expected to be slower, especially for multi-page PDFs.

## Local structural tests (non-NVIDIA)

```bash
uv sync --extra dev
OCR_LOAD_MODEL=false uv run pytest
OCR_LOAD_MODEL=false uv run uvicorn app.main:app --port 8000
```

A local test pass is not proof of GPU inference or OCR accuracy.

## Statement benchmark harness

Benchmark actual `bank_statement_v1` API responses without changing the extraction path:

```bash
python scripts/benchmark_statements.py \
  --endpoint http://localhost:8000/api/v1/ocr \
  statement-a.pdf statement-b.pdf \
  --output benchmark-report.json
```

The report records per-sample pipeline `processing_time`, end-to-end latency percentiles, transaction/reconciliation/review counts, and VLM exception counts. Ground truth is optional; no field or row accuracy is emitted unless `--ground-truth` is supplied. Supply JSON keyed by input filename (or an object with a `samples` key), for example:

```json
{
  "statement-a.pdf": {
    "account_number": "001-2-34567-8",
    "transactions": [{"date": "01-01-25", "debit": 100.0, "balance": 900.0}]
  }
}
```

With truth, the report adds exact field accuracy and exact ordered row precision, recall, and F1 for only the fields present in the truth file. VLM calls that succeed are not exposed by the current API response, so the harness reports only response-evidenced VLM exception rows/events rather than inventing a call count.
