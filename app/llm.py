from __future__ import annotations

import json
import logging
import math
import urllib.error
import urllib.request
from dataclasses import dataclass

from app.config import Settings
from app.schemas import TaxInvoiceData

logger = logging.getLogger(__name__)


class LLMExtractionError(RuntimeError):
    pass


class LLMExtractionValidationError(LLMExtractionError):
    pass


def prepare_llm_ocr_context(extracted_text: str) -> str:
    """Keep the LLM input within context while preserving the recognized text."""
    return extracted_text


@dataclass(frozen=True)
class LLMExtractionResult:
    data: TaxInvoiceData
    model: str


class OpenAICompatibleExtractor:
    """Optional downstream extractor for Ollama/Qwen or another compatible endpoint."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def extract_tax_invoice(self, ocr_text: str, prompt: str) -> LLMExtractionResult:
        schema = TaxInvoiceData.model_json_schema()
        system = (
            "You extract structured data from OCR text. Return JSON only, matching the supplied "
            "JSON schema exactly. Never invent values. Use null for unreadable or missing fields. "
            "Preserve Thai text and Buddhist-calendar dates as printed. "
            "Use OCR block coordinates as evidence; never combine values from unrelated columns. "
            "If financial totals conflict, return null for the conflicting financial fields."
        )
        user = (
            f"User extraction instruction:\n{prompt}\n\n"
            f"JSON schema:\n{json.dumps(schema, ensure_ascii=False)}\n\n"
            f"OCR text:\n{ocr_text}"
        )
        payload = {
            "model": self.settings.llm_model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.settings.llm_api_key:
            headers["Authorization"] = f"Bearer {self.settings.llm_api_key}"
        request = urllib.request.Request(
            self.settings.llm_base_url.rstrip("/") + "/chat/completions",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.settings.llm_timeout_seconds) as response:
                response_data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise LLMExtractionError(f"LLM request failed: {type(exc).__name__}") from exc

        try:
            content = response_data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("LLM content is not text")
            content = content.strip()
            if content.startswith("```"):
                content = content.strip("`").removeprefix("json").strip()
            data = TaxInvoiceData.model_validate(json.loads(content))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise LLMExtractionError("LLM returned invalid tax invoice JSON") from exc
        return LLMExtractionResult(data=data, model=self.settings.llm_model)


def validate_llm_result(candidate: TaxInvoiceData, baseline: TaxInvoiceData) -> None:
    """Reject model output that conflicts with deterministic OCR extraction."""
    for field in ("invoice_number", "invoice_date", "subtotal", "vat_amount", "grand_total"):
        expected = getattr(baseline, field)
        actual = getattr(candidate, field)
        if expected is None or actual is None:
            continue
        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            matches = math.isclose(float(expected), float(actual), abs_tol=0.01)
        else:
            matches = expected == actual
        if not matches:
            raise LLMExtractionValidationError(f"LLM field conflicts with OCR extraction: {field}")

    if candidate.vat_rate is not None:
        if 0 < candidate.vat_rate <= 1:
            candidate.vat_rate = round(candidate.vat_rate * 100, 4)
        if not math.isclose(float(candidate.vat_rate), 0.0, abs_tol=0.01) and not math.isclose(
            float(candidate.vat_rate), 7.0, abs_tol=0.01
        ):
            raise LLMExtractionValidationError("LLM returned an unsupported VAT rate")
    if baseline.vat_rate is not None and candidate.vat_rate is not None:
        if not math.isclose(float(candidate.vat_rate), float(baseline.vat_rate), abs_tol=0.01):
            raise LLMExtractionValidationError("LLM VAT rate conflicts with OCR extraction")


def preserve_party_contact_evidence(candidate: TaxInvoiceData, baseline: TaxInvoiceData) -> None:
    """Do not allow an LLM to invent contact data from unrelated OCR text."""
    candidate.seller.phone = baseline.seller.phone
    candidate.buyer.phone = baseline.buyer.phone
    if candidate.seller.tax_id is None:
        candidate.seller.tax_id = baseline.seller.tax_id
    if candidate.buyer.tax_id is None:
        candidate.buyer.tax_id = baseline.buyer.tax_id

    if (
        candidate.subtotal is not None
        and candidate.vat_amount is not None
        and candidate.grand_total is not None
        and not math.isclose(
            candidate.subtotal + candidate.vat_amount,
            candidate.grand_total,
            abs_tol=0.01,
        )
    ):
        raise LLMExtractionValidationError("LLM financial totals do not reconcile")

    if candidate.items and candidate.subtotal is not None:
        amounts = [item.amount for item in candidate.items if item.amount is not None]
        if any(item.amount is None for item in candidate.items):
            raise LLMExtractionValidationError("LLM item amount is missing")
        if not math.isclose(sum(amounts), candidate.subtotal, abs_tol=0.05):
            raise LLMExtractionValidationError("LLM item total conflicts with subtotal")


def preserve_rule_evidence(candidate: TaxInvoiceData, baseline: TaxInvoiceData) -> None:
    """Retain deterministic OCR values when an LLM omits or contradicts them."""
    preserve_party_contact_evidence(candidate, baseline)
    if baseline.seller.tax_id is not None:
        candidate.seller.tax_id = baseline.seller.tax_id
    if baseline.buyer.tax_id is not None:
        candidate.buyer.tax_id = baseline.buyer.tax_id
    elif candidate.buyer.tax_id is not None and candidate.buyer.tax_id == candidate.seller.tax_id:
        candidate.buyer.tax_id = None
    for field in ("invoice_number", "invoice_date", "subtotal", "vat_amount", "grand_total"):
        if getattr(candidate, field) is None:
            setattr(candidate, field, getattr(baseline, field))
