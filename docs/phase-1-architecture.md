# Phase 1 Architecture and Compatibility Decision

## Inspected environment

Inspection date: 2026-11-30.

The current development host is macOS 26.3.1 on Apple M3 (arm64), 16 GiB RAM, Python 3.9.6 by default (Python 3.11 is separately available), Docker 29.4.0 and Docker Compose 5.1.1. There is no NVIDIA GPU and no `nvidia-smi`. This host can validate schemas, PDF/image handling, HTTP behavior, and container configuration. It cannot validate CUDA, RTX 5060 Ti compatibility, GPU throughput, VRAM, or real Paddle GPU inference.

The target remains Ubuntu Server x86_64 with one NVIDIA RTX 5060 Ti 16 GiB and NVIDIA Container Toolkit.

## Version decision

Pinned Phase 1 target:

- Python 3.11
- PaddlePaddle GPU 3.3.1, CUDA 12.9 wheel index
- PaddleOCR 3.7.0
- PP-OCRv5 mobile detector: `PP-OCRv5_mobile_det`
- Thai/English recognizer: `th_PP-OCRv5_mobile_rec`
- CUDA runtime family: 12.9 (bundled by the Paddle wheel)
- Linux NVIDIA driver: at least 575.51.03 for CUDA 12.9; use the current production driver recommended for RTX 5060 Ti

Why CUDA 12.9: RTX 5060 Ti is a Blackwell-generation card. The currently published Paddle 3.3.1 images/wheels include CUDA 12.9, while the older CUDA 12.6 baseline is not the preferred first choice for this GPU generation. The official Paddle Linux install page publishes `paddlepaddle-gpu==3.3.0` for cu129, and the registry publishes `paddle:3.3.1-gpu-cuda12.9-cudnn9.9`. PaddleOCR 3.7.0 declares `paddlex[ocr-core]>=3.7.0,<3.8.0`. Exact compatibility still must be proven on the target.

Verified model availability: the official `PP-OCRv5_mobile_det` and `th_PP-OCRv5_mobile_rec` inference archives both respond HTTP 200. Approximate archive sizes are 4.7 MiB and 7.7 MiB respectively; these archive sizes are not runtime VRAM measurements.

Sources:

- Paddle Linux pip install: https://www.paddlepaddle.org.cn/documentation/docs/en/install/pip/linux-pip_en.html
- CUDA 12.9 release notes/driver table: https://docs.nvidia.com/cuda/archive/12.9.0/cuda-toolkit-release-notes/index.html
- PaddleOCR model docs: https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/pipeline_usage/OCR.md
- PyPI release metadata: https://pypi.org/project/paddleocr/

## Phase 1 architecture

```text
Hono (future caller)
       |
       | multipart HTTP, synchronous internal Phase 1 endpoint
       v
FastAPI /api/v1/ocr
  |- upload boundary: size, extension/signature, page/pixel limits
  |- PDF renderer: PyMuPDF, one page at a time
  |- image decoder: Pillow, one image at a time
  |- PaddleOCR provider: one model instance loaded at startup
  |- process-local GPU semaphore (default concurrency 1)
  `- normalized Pydantic JSON
```

The endpoint is synchronous only for Phase 1 verification. Redis queue, asynchronous job endpoints, persistent status/retry/cancellation/DLQ, PP-StructureV3, tables, and VLM are intentionally deferred to later phases. The Hono app will call this internal service; authentication and business/accounting logic do not belong here.

The API process must run with one Uvicorn worker. Multiple Uvicorn workers would load duplicate GPU models. GPU inference concurrency starts at one and must only be raised after benchmarking.

## CPU functional-test mode

`Dockerfile.cpu` and `docker-compose.cpu.yml` provide a separate x86_64 Linux CPU deployment. It installs `paddlepaddle==3.3.0`, sets `OCR_DEVICE=cpu`, does not request an NVIDIA runtime, and listens on port 8001 by default. This mode is for real OCR functional checks only; it does not validate CUDA, GPU memory, throughput, or production capacity.

## Target acceptance gate

Before calling Phase 1 GPU-ready on Ubuntu:

1. `nvidia-smi` shows the RTX 5060 Ti and driver >= 575.51.03.
2. `docker run --rm --gpus all nvidia/cuda:12.9.1-base-ubuntu22.04 nvidia-smi` succeeds.
3. In the service container, Paddle is 3.3.1, `paddle.is_compiled_with_cuda()` is true, and device count is one.
4. `/api/v1/health` reports model ready on `gpu:0`.
5. Real Thai image and multi-page PDF return non-empty Thai text with page order, confidence, and quadrilateral boxes.
6. Record peak VRAM with `nvidia-smi`, latency, and errors. No production-capacity claim is allowed from local structural tests.
