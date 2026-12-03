from __future__ import annotations

from enum import Enum
from typing import Any, Literal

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


class ResponseSchema(str, Enum):
    raw_ocr = "raw_ocr"
    tax_invoice_v1 = "tax_invoice_v1"
    bank_statement_v1 = "bank_statement_v1"


class Point(BaseModel):
    x: float
    y: float


class BoundingBox(BaseModel):
    points: list[Point] = Field(min_length=4, max_length=4)


class TextBlock(BaseModel):
    text: str
    confidence: float | None = Field(default=None, ge=0, le=1)
    bounding_box: BoundingBox


class PartyData(BaseModel):
    name: str | None = None
    tax_id: str | None = None
    address: str | None = None
    phone: str | None = None


class TaxInvoiceItem(BaseModel):
    description: str | None = None
    quantity: float | None = None
    unit_price: float | None = None
    amount: float | None = None
    net_amount: float | None = None
    line_vat_amount: float | None = None


class TaxInvoiceData(BaseModel):
    invoice_number: str | None = None
    invoice_date: str | None = None
    seller: PartyData = PartyData()
    buyer: PartyData = PartyData()
    items: list[TaxInvoiceItem] = Field(default_factory=list)
    subtotal: float | None = None
    vat_rate: float | None = None
    vat_amount: float | None = None
    grand_total: float | None = None


class FieldQuality(BaseModel):
    confidence: float = Field(ge=0, le=1)
    source: str
    validation: str
    evidence: str | None = None


class StructuredDocument(BaseModel):
    schema_version: str = "1.0"
    extraction_status: Literal["not_available", "partial", "completed"] = "not_available"
    document_type: DocumentType
    data: Any | None = None
    field_quality: dict[str, FieldQuality] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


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
    prompt: str | None = None
    response_type: ResponseType = ResponseType.json
    response_schema: ResponseSchema = Field(default=ResponseSchema.raw_ocr, alias="schema")
    status: str = "completed"
    page_count: int
    pages: list[PageResult]
    processing_time: float = Field(description="Total processing time in seconds", ge=0)
    model_information: ModelInformation
    structured_data: StructuredDocument
    structured_documents: list[StructuredDocument] = Field(default_factory=list, exclude=True)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}


class TaxInvoiceResponse(BaseModel):
    job_id: str
    document_type: DocumentType = DocumentType.tax_invoice
    prompt: str | None = None
    response_type: ResponseType = ResponseType.json
    response_schema: ResponseSchema = Field(
        default=ResponseSchema.tax_invoice_v1, alias="schema"
    )
    status: str = "completed"
    page_count: int
    extracted_text: str
    processing_time: float = Field(ge=0)
    model_information: ModelInformation
    structured_data: StructuredDocument
    documents: list[StructuredDocument] = Field(default_factory=list)
    document_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}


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
    memory_used_mb: int | None = None
    memory_total_mb: int | None = None
    error: str | None = None
