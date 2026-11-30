#!/usr/bin/env bash
set -euo pipefail

COMPOSE_FILE=docker-compose.cpu.yml
PORT=${OCR_CPU_PORT:-8001}

docker compose -f "$COMPOSE_FILE" build ocr-api-cpu
docker compose -f "$COMPOSE_FILE" up -d ocr-api-cpu
curl --fail --retry 30 --retry-delay 10 --retry-all-errors \
  "http://127.0.0.1:${PORT}/api/v1/health"
printf '\n'
curl --fail "http://127.0.0.1:${PORT}/api/v1/health/gpu"
printf '\n'
