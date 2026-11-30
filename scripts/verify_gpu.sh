#!/usr/bin/env bash
set -euo pipefail

printf '%s\n' '== Host GPU =='
nvidia-smi

printf '%s\n' '== Docker GPU passthrough =='
docker run --rm --gpus all nvidia/cuda:12.9.1-base-ubuntu22.04 nvidia-smi

printf '%s\n' '== Paddle runtime =='
docker compose run --rm --no-deps ocr-api python -c \
  'import paddle; print("paddle", paddle.__version__); print("cuda", paddle.is_compiled_with_cuda()); print("devices", paddle.device.cuda.device_count()); paddle.utils.run_check()'

printf '%s\n' '== API health =='
docker compose up -d ocr-api
curl --fail --retry 30 --retry-delay 10 --retry-all-errors \
  http://127.0.0.1:${OCR_PORT:-8000}/api/v1/health
printf '\n'
curl --fail http://127.0.0.1:${OCR_PORT:-8000}/api/v1/health/gpu
printf '\n'
