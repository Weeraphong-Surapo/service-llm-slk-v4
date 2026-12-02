from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("OCR_APP_NAME", "OCR Engine Service")
    device: str = os.getenv("OCR_DEVICE", "gpu:0")
    load_model: bool = _bool("OCR_LOAD_MODEL", True)
    model_language: str = os.getenv("OCR_LANGUAGE", "th")
    detection_model: str = os.getenv("OCR_DETECTION_MODEL", "PP-OCRv5_mobile_det")
    recognition_model: str = os.getenv("OCR_RECOGNITION_MODEL", "th_PP-OCRv5_mobile_rec")
    inference_concurrency: int = int(os.getenv("OCR_INFERENCE_CONCURRENCY", "1"))
    document_concurrency: int = int(os.getenv("OCR_DOCUMENT_CONCURRENCY", "1"))
    vlm_concurrency: int = int(os.getenv("VLM_CONCURRENCY", "1"))
    render_dpi: int = int(os.getenv("OCR_RENDER_DPI", "200"))
    image_scale: float = float(os.getenv("OCR_IMAGE_SCALE", "1.5"))
    max_pages: int = int(os.getenv("OCR_MAX_PAGES", "20"))
    max_upload_bytes: int = int(os.getenv("OCR_MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))
    max_image_pixels: int = int(os.getenv("OCR_MAX_IMAGE_PIXELS", "50000000"))
    low_confidence_threshold: float = float(os.getenv("OCR_LOW_CONFIDENCE", "0.60"))
    statement_ocr_date_confidence_threshold: float = float(
        os.getenv("STATEMENT_OCR_DATE_CONFIDENCE_THRESHOLD", "0.60")
    )
    statement_ocr_debit_confidence_threshold: float = float(
        os.getenv("STATEMENT_OCR_DEBIT_CONFIDENCE_THRESHOLD", "0.60")
    )
    statement_ocr_credit_confidence_threshold: float = float(
        os.getenv("STATEMENT_OCR_CREDIT_CONFIDENCE_THRESHOLD", "0.60")
    )
    statement_ocr_balance_confidence_threshold: float = float(
        os.getenv("STATEMENT_OCR_BALANCE_CONFIDENCE_THRESHOLD", "0.60")
    )
    llm_enabled: bool = _bool("LLM_ENABLED", False)
    llm_base_url: str = os.getenv("LLM_BASE_URL", "http://ollama:11434/v1")
    llm_model: str = os.getenv("LLM_MODEL", "qwen2.5:7b")
    llm_api_key: str | None = os.getenv("LLM_API_KEY") or None
    llm_timeout_seconds: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "30"))
    vlm_base_url: str = os.getenv("VLM_BASE_URL", "http://ollama:11434")

    def validate(self) -> None:
        if self.inference_concurrency < 1:
            raise ValueError("OCR_INFERENCE_CONCURRENCY must be at least 1")
        if self.document_concurrency < 1:
            raise ValueError("OCR_DOCUMENT_CONCURRENCY must be at least 1")
        if self.vlm_concurrency < 1:
            raise ValueError("VLM_CONCURRENCY must be at least 1")
        if not 72 <= self.render_dpi <= 400:
            raise ValueError("OCR_RENDER_DPI must be between 72 and 400")
        if not 1.0 <= self.image_scale <= 2.0:
            raise ValueError("OCR_IMAGE_SCALE must be between 1.0 and 2.0")
        if self.max_pages < 1:
            raise ValueError("OCR_MAX_PAGES must be at least 1")
        if self.max_upload_bytes < 1 or self.max_image_pixels < 1:
            raise ValueError("upload and image limits must be positive")
        if not 0 <= self.low_confidence_threshold <= 1:
            raise ValueError("OCR_LOW_CONFIDENCE must be between 0 and 1")
        for name, threshold in self.statement_ocr_field_confidence_thresholds.items():
            if not 0 <= threshold <= 1:
                raise ValueError(
                    f"STATEMENT_OCR_{name.upper()}_CONFIDENCE_THRESHOLD must be between 0 and 1"
                )
        if self.llm_timeout_seconds <= 0:
            raise ValueError("LLM_TIMEOUT_SECONDS must be positive")

    @property
    def statement_ocr_field_confidence_thresholds(self) -> dict[str, float]:
        return {
            "date": self.statement_ocr_date_confidence_threshold,
            "debit": self.statement_ocr_debit_confidence_threshold,
            "credit": self.statement_ocr_credit_confidence_threshold,
            "balance": self.statement_ocr_balance_confidence_threshold,
        }


settings = Settings()
settings.validate()
