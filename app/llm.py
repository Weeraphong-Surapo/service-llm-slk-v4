from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

from app.config import Settings
from app.schemas import TaxInvoiceData

logger = logging.getLogger(__name__)


class LLMExtractionError(RuntimeError):
    pass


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
            "Preserve Thai text and Buddhist-calendar dates as printed."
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
