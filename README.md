# OCR Engine Service — Phase 1

Standalone FastAPI + PaddleOCR GPU service for Thai/English PDF, JPEG, and PNG documents.

Implemented now:

- PP-OCRv5 mobile detection and Thai/English recognition
- One model instance loaded during startup
- PDF rendering one page at a time with page/pixel/upload limits
- Normalized Pydantic output: text, confidence, quadrilateral boxes, warnings
- GPU/model diagnostics and model listing
- Docker Compose declaration for one NVIDIA GPU

Intentionally deferred: Redis/async job endpoints, retries/DLQ/cancellation, PP-StructureV3/tables, VLM, business rules, authentication, Qdrant, and Excel.

## API

- `GET /api/v1/health`
- `GET /api/v1/health/gpu`
- `GET /api/v1/models`
- `POST /api/v1/ocr` (`multipart/form-data`: `file`, optional `document_type`)
- Swagger: `GET /docs`

Example:

```bash
curl -F 'file=@thai-invoice.pdf' \
  -F 'document_type=tax_invoice' \
  http://localhost:8000/api/v1/ocr
```

## Target deployment

Prerequisites: Ubuntu x86_64, RTX 5060 Ti, NVIDIA driver >= 575.51.03, Docker, NVIDIA Container Toolkit.

```bash
cp .env.example .env
docker compose build
docker compose up -d
curl http://localhost:8000/api/v1/health
curl http://localhost:8000/api/v1/health/gpu
```

First startup downloads official models into the persistent `paddle-model-cache` volume and can take several minutes. Keep Uvicorn at one worker to avoid loading duplicate models.

Run the target checks in `scripts/verify_gpu.sh`, then test a real Thai image and PDF. See `docs/phase-1-architecture.md` for compatibility rationale and acceptance gates.

## Local structural tests (non-NVIDIA)

```bash
uv sync --extra dev
OCR_LOAD_MODEL=false uv run pytest
OCR_LOAD_MODEL=false uv run uvicorn app.main:app --port 8000
```

A local test pass is not proof of GPU inference or OCR accuracy.
