from __future__ import annotations

import json
from types import SimpleNamespace

from app.config import Settings
import pytest

from app.llm import (
    LLMExtractionValidationError,
    OpenAICompatibleExtractor,
    validate_llm_result,
)
from app.schemas import TaxInvoiceData, TaxInvoiceItem


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "invoice_number": "RC928",
                                    "invoice_date": "16/11/2563",
                                    "seller": {},
                                    "buyer": {},
                                    "items": [],
                                    "subtotal": 934.58,
                                    "vat_rate": 7,
                                    "vat_amount": 65.42,
                                    "grand_total": 1000,
                                }
                            )
                        }
                    }
                ]
            }
        ).encode()


def test_openai_compatible_extractor_validates_structured_json(monkeypatch):
    monkeypatch.setattr(
        "app.llm.urllib.request.urlopen",
        lambda request, timeout: FakeResponse(),
    )
    result = OpenAICompatibleExtractor(
        Settings(llm_enabled=True, llm_base_url="http://llm.test/v1", llm_model="qwen2.5:7b")
    ).extract_tax_invoice("ยอดรวม 1,000", "extract totals")
    assert result.model == "qwen2.5:7b"
    assert result.data.grand_total == 1000


def test_rejects_llm_result_that_conflicts_with_rule_based_totals():
    baseline = TaxInvoiceData(
        items=[TaxInvoiceItem(description="Phone 8 - 64GB", amount=29000)],
        subtotal=29000,
        vat_amount=2030,
        grand_total=31030,
    )
    candidate = TaxInvoiceData(
        items=[
            TaxInvoiceItem(description="Phone 8 - 64GB", amount=29000),
            TaxInvoiceItem(description="duplicate", amount=29000),
        ],
        subtotal=58000,
        vat_amount=4060,
        grand_total=62060,
    )

    with pytest.raises(LLMExtractionValidationError):
        validate_llm_result(candidate, baseline)


def test_normalizes_fractional_vat_rate():
    baseline = TaxInvoiceData(vat_rate=7)
    candidate = TaxInvoiceData(vat_rate=0.07)

    validate_llm_result(candidate, baseline)

    assert candidate.vat_rate == 7


def test_rejects_suspicious_vat_rate():
    with pytest.raises(LLMExtractionValidationError):
        validate_llm_result(TaxInvoiceData(vat_rate=25), TaxInvoiceData())
