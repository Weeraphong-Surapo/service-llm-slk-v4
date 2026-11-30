from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class DocumentType(str, Enum):
    tax_invoice = "tax_invoice"
    input_tax = "input_tax"
    output_tax = "output_tax"
    receipt = "receipt"
    invoice = "invoice"
    bank_statement = "bank_statement"
    general = "general"


class ResponseType(str, Enum):
    json = "json"
    text = "text"


class Point(BaseModel):
    x: float
    y: float


class BoundingBox(BaseModel):
    points: list[Point] = Field(min_length=4, max_length=4)


class TextBlock(BaseModel):
    text: str
    confidence: float | None = Field(default=None, ge=0, le=1)
    bounding_box: BoundingBox


class PageResult(BaseModel):
    page_number: int = Field(ge=1)
    extracted_text: str
    text_blocks: list[TextBlock]
    bounding_boxes: list[BoundingBox]
    confidence: float | None = Field(default=None, ge=0, le=1)
    tables: list[dict[str, Any]] = Field(default_factory=list)
    layout: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ModelInformation(BaseModel):
    provider: str = "PaddleOCR"
    ocr_version: str = "PP-OCRv5"
    detection_model: str
    recognition_model: str
    device: str
    paddle_version: str | None = None
    paddleocr_version: str | None = None


class DocumentResult(BaseModel):
    job_id: str
    document_type: DocumentType
    response_type: ResponseType = ResponseType.json
    status: str = "completed"
    page_count: int
    pages: list[PageResult]
    processing_time: float = Field(description="Total processing time in seconds", ge=0)
    model_information: ModelInformation
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str
    model_ready: bool
    device: str
    model_error: str | None = None


class GPUHealthResponse(BaseModel):
    available: bool
    paddle_installed: bool
    paddle_version: str | None = None
    compiled_with_cuda: bool = False
    device_count: int = 0
    configured_device: str
    error: str | None = None
