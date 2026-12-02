from __future__ import annotations

import os
import logging
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import settings
from app.document import DocumentValidationError, detect_document_kind, iter_document_pages
from app.engine import ModelUnavailableError, PaddleOCRProvider, gpu_diagnostics
from app.limits import DocumentAdmissionController
from app.extractor import build_field_quality, extract_tax_invoice, sanitize_financial_data
from app.llm import (
    LLMExtractionError,
    LLMExtractionValidationError,
    OpenAICompatibleExtractor,
    prepare_llm_ocr_context,
    preserve_rule_evidence,
)
from app.observability import StatementJobObservability
from app.statement import extract_bank_statement_hybrid
from app.vlm import LocalVisionExtractor
from app.schemas import (
    DocumentResult,
    DocumentType,
    GPUHealthResponse,
    HealthResponse,
    ModelInformation,
    ResponseType,
    ResponseSchema,
    StructuredDocument,
    TaxInvoiceResponse,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.document_admission = DocumentAdmissionController(settings.document_concurrency)
    app.state.vlm_semaphore = threading.BoundedSemaphore(settings.vlm_concurrency)
    provider = PaddleOCRProvider(settings)
    if settings.load_model:
        await run_in_threadpool(provider.initialize)
    else:
        provider.error = "Model loading disabled by OCR_LOAD_MODEL"
    app.state.ocr_provider = provider
    yield


app = FastAPI(
    title="OCR Engine Service",
    version="0.1.0",
    description="Phase 1 internal OCR API. Async jobs/Redis arrive in Phase 3.",
    lifespan=lifespan,
)


@app.middleware("http")
async def document_admission(request: Request, call_next):
    if request.url.path != "/api/v1/ocr":
        return await call_next(request)
    admission: DocumentAdmissionController = request.app.state.document_admission
    if not admission.try_acquire():
        return JSONResponse(status_code=429, content={"detail": "Document processing capacity is exhausted"})
    try:
        return await call_next(request)
    finally:
        admission.release()


@app.get("/api/v1/health", response_model=HealthResponse)
def health() -> HealthResponse:
    provider: PaddleOCRProvider = app.state.ocr_provider
    return HealthResponse(
        status="ready" if provider.ready else "degraded",
        model_ready=provider.ready,
        device=settings.device,
        model_error=provider.error,
    )


@app.get("/api/v1/health/gpu", response_model=GPUHealthResponse)
def health_gpu() -> GPUHealthResponse:
    return GPUHealthResponse.model_validate(gpu_diagnostics(settings.device))


@app.get("/api/v1/models", response_model=list[ModelInformation])
def models() -> list[ModelInformation]:
    provider: PaddleOCRProvider = app.state.ocr_provider
    return [provider.model_information()]


async def _save_upload(upload: UploadFile) -> Path:
    suffix = Path(upload.filename or "upload").suffix.lower()
    file_descriptor, temporary_name = tempfile.mkstemp(prefix="ocr-", suffix=suffix)
    total = 0
    try:
        with os.fdopen(file_descriptor, "wb") as target:
            while chunk := await upload.read(1024 * 1024):
                total += len(chunk)
                if total > settings.max_upload_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Upload exceeds {settings.max_upload_bytes} bytes",
                    )
                target.write(chunk)
        if total == 0:
            raise HTTPException(status_code=422, detail="Uploaded file is empty")
        return Path(temporary_name)
    except Exception:
        Path(temporary_name).unlink(missing_ok=True)
        raise
    finally:
        await upload.close()


def _process_document(
    provider: PaddleOCRProvider,
    path: Path,
    kind: str,
    document_type: DocumentType,
    response_type: ResponseType,
    response_schema: ResponseSchema,
    prompt: str | None,
    job_id: str | None = None,
    vlm_semaphore: threading.BoundedSemaphore | None = None,
) -> DocumentResult:
    started = time.perf_counter()
    job_id = job_id or str(uuid.uuid4())
    statement_observability = (
        StatementJobObservability(job_id=job_id)
        if response_schema == ResponseSchema.bank_statement_v1
        else None
    )
    pages = []
    statement_images = {}
    try:
        page_iterator = iter_document_pages(path, kind, settings)
        while True:
            render_started = time.perf_counter()
            try:
                page_number, image = next(page_iterator)
            except StopIteration:
                break
            finally:
                if statement_observability is not None:
                    statement_observability.add_stage_duration("render", time.perf_counter() - render_started)
            if response_schema == ResponseSchema.bank_statement_v1:
                ocr_started = time.perf_counter()
                try:
                    pages.append(provider.recognize(image, page_number))
                    statement_images[page_number] = image
                except Exception:
                    image.close()
                    raise
                finally:
                    if statement_observability is not None:
                        statement_observability.add_stage_duration("ocr", time.perf_counter() - ocr_started)
            else:
                try:
                    pages.append(provider.recognize(image, page_number))
                finally:
                    image.close()
    finally:
        path.unlink(missing_ok=True)
    warnings = sorted({warning for page in pages for warning in page.warnings})
    structured_documents = []
    if response_schema == ResponseSchema.tax_invoice_v1:
        for page in pages:
            document = extract_tax_invoice([page], prompt)
            if settings.llm_enabled and prompt:
                try:
                    llm_result = OpenAICompatibleExtractor(settings).extract_tax_invoice(
                        prepare_llm_ocr_context(page.extracted_text), prompt
                    )
                    if document.data is not None:
                        preserve_rule_evidence(llm_result.data, document.data)
                        filled = {
                            field
                            for field in ("invoice_date", "invoice_number", "subtotal", "vat_amount", "grand_total")
                            if getattr(document.data, field) is None and getattr(llm_result.data, field) is not None
                        }
                        document.warnings = [
                            warning
                            for warning in document.warnings
                            if warning != "prompt_received"
                            and warning.removeprefix("missing_") not in filled
                        ]
                        document.warnings.extend(f"llm_filled_{field}" for field in sorted(filled))
                    document.data = llm_result.data
                    sanitize_financial_data(document.data, document.warnings)
                    document.extraction_status = "completed"
                    document.field_quality = build_field_quality(
                        llm_result.data, [page], source="llm_validated", warnings=document.warnings
                    )
                except LLMExtractionValidationError:
                    document.warnings.append("llm_extraction_invalid_using_rules")
                    logger.warning("LLM extraction conflicted with OCR; retaining rule-based result")
                except LLMExtractionError:
                    document.warnings.append("llm_extraction_failed_using_rules")
                    logger.exception("Optional LLM extraction failed; retaining rule-based result")
            structured_documents.append(document)
        structured_data = (
            structured_documents[0]
            if len(structured_documents) == 1
            else StructuredDocument(
                document_type=document_type,
                extraction_status="partial",
                warnings=["multiple_documents_use_documents_array"],
            )
        )
    elif response_schema == ResponseSchema.bank_statement_v1:
        assert statement_observability is not None
        try:
            vision_extractor = (
                LocalVisionExtractor(settings.vlm_base_url, "qwen2.5vl:7b")
                if vlm_semaphore is None
                else LocalVisionExtractor(
                    settings.vlm_base_url,
                    "qwen2.5vl:7b",
                    semaphore=vlm_semaphore,
                )
            )
            statement = extract_bank_statement_hybrid(
                pages,
                statement_images,
                vision_extractor,
                ocr_confidence_thresholds=settings.statement_ocr_field_confidence_thresholds,
                observability=statement_observability,
            )
        finally:
            for image in statement_images.values():
                image.close()
        structured_data = StructuredDocument(
            document_type=document_type,
            extraction_status="completed" if statement.data.transactions else "partial",
            data=statement.data.model_dump(),
            warnings=statement.warnings,
        )
        structured_documents.append(structured_data)
        statement_observability.log_completion(
            page_count=len(pages),
            transaction_count=len(statement.data.transactions),
            exception_count=sum(len(transaction.exception_codes) for transaction in statement.data.transactions),
            review_count=sum(transaction.review_required for transaction in statement.data.transactions),
        )
    else:
        structured_data = StructuredDocument(document_type=document_type)
    result = DocumentResult(
        job_id=job_id,
        document_type=document_type,
        prompt=prompt,
        response_type=response_type,
        page_count=len(pages),
        pages=pages,
        processing_time=time.perf_counter() - started,
        model_information=provider.model_information(),
        structured_data=structured_data,
        structured_documents=structured_documents,
        warnings=warnings,
    )
    result.response_schema = response_schema
    return result


def _as_text(result: DocumentResult) -> str:
    return "\n\n".join(
        f"Page {page.page_number}\n{page.extracted_text}" for page in result.pages
    )


def _as_tax_invoice_response(result: DocumentResult) -> TaxInvoiceResponse:
    response = TaxInvoiceResponse(
        job_id=result.job_id,
        document_type=result.document_type,
        prompt=result.prompt,
        response_type=result.response_type,
        status=result.status,
        page_count=result.page_count,
        extracted_text=_as_text(result),
        processing_time=result.processing_time,
        model_information=result.model_information,
        structured_data=result.structured_data,
        documents=result.structured_documents,
        document_count=len(result.structured_documents),
        warnings=result.warnings,
        errors=result.errors,
    )
    response.response_schema = result.response_schema
    return response


@app.post(
    "/api/v1/ocr",
    response_model=DocumentResult | TaxInvoiceResponse,
)
async def ocr(
    file: Annotated[UploadFile, File(description="PDF, JPEG, or PNG")],
    document_type: Annotated[DocumentType, Form()] = DocumentType.general,
    response_type: Annotated[ResponseType, Query(description="Response format")]=ResponseType.json,
    response_schema: Annotated[
        ResponseSchema, Query(alias="schema", description="Response schema")
    ] = ResponseSchema.raw_ocr,
    prompt: Annotated[str | None, Form(description="Optional extraction instruction")] = None,
) -> DocumentResult | TaxInvoiceResponse | PlainTextResponse:
    provider: PaddleOCRProvider = app.state.ocr_provider
    if not provider.ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=provider.error or "OCR model is unavailable",
        )
    job_id = str(uuid.uuid4())
    path = await _save_upload(file)
    try:
        kind = detect_document_kind(path, file.filename, file.content_type)
        result = await run_in_threadpool(
            _process_document,
            provider,
            path,
            kind,
            document_type,
            response_type,
            response_schema,
            prompt,
            job_id,
            app.state.vlm_semaphore,
        )
        if response_type == ResponseType.text:
            return PlainTextResponse(
                content=_as_text(result),
                media_type="text/plain",
                headers={"X-Response-Type": ResponseType.text.value},
            )
        if response_schema == ResponseSchema.tax_invoice_v1:
            return _as_tax_invoice_response(result)
        return result
    except DocumentValidationError as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelUnavailableError as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except HTTPException:
        path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        path.unlink(missing_ok=True)
        logger.exception("OCR processing failed for uploaded document")
        raise HTTPException(status_code=500, detail=f"OCR processing failed: {type(exc).__name__}") from exc
