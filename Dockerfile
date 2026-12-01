# syntax=docker/dockerfile:1.7

FROM python:3.11.14-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
 PYTHONUNBUFFERED=1 \
 PIP_DEFAULT_TIMEOUT=180 \
 PIP_RETRIES=5 \
 PADDLE_PDX_MODEL_SOURCE=BOS \
 OCR_DEVICE=gpu:0

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /service

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --upgrade pip

# Keep this layer independent from the application requirements. The large GPU
# wheel is reused when only app code or small dependencies change.
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install \
      --timeout 180 \
      --retries 5 \
      --index-url https://www.paddlepaddle.org.cn/packages/stable/cu129/ \
      paddlepaddle-gpu==3.3.1

RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --timeout 180 --retries 5 -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 ocr \
    && mkdir -p /home/ocr/.paddlex \
    && chown -R ocr:ocr /service /home/ocr
USER ocr

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=180s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8000/api/v1/health | grep -q '"model_ready":true' || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
