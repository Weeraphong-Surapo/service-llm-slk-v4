from __future__ import annotations

import json
from types import SimpleNamespace

from app.config import Settings
import pytest

from app.llm import (
    LLMExtractionValidationError,
    OpenAICompatibleExtractor,
    prepare_llm_ocr_context,
    preserve_party_contact_evidence,
    preserve_rule_evidence,
    validate_llm_result,
)
from app.schemas import PartyData, TaxInvoiceData, TaxInvoiceItem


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


def test_does_not_keep_llm_phone_not_supported_by_ocr_baseline():
    baseline = TaxInvoiceData(seller=PartyData(phone=None), buyer=PartyData(phone="0812345678"))
    candidate = TaxInvoiceData(seller=PartyData(phone="8 - 64GB"), buyer=PartyData(phone=None))

    preserve_party_contact_evidence(candidate, baseline)

    assert candidate.seller.phone is None
    assert candidate.buyer.phone == "0812345678"


def test_llm_context_uses_recognized_text_without_coordinate_blob():
    text = "เลขที่ V0-2026-09-642\nรวมเป็นเงิน 13,999.00"

    assert prepare_llm_ocr_context(text) == text


def test_rule_evidence_keeps_invoice_number_and_party_tax_ids_when_llm_omits_or_invents_them():
    baseline = TaxInvoiceData(
        invoice_number="RC928",
        seller=PartyData(tax_id="0123456587698"),
        buyer=PartyData(tax_id="1092300098712"),
    )
    candidate = TaxInvoiceData(
        seller=PartyData(tax_id="0123456587698"),
        buyer=PartyData(tax_id="0123456587698"),
    )

    preserve_rule_evidence(candidate, baseline)

    assert candidate.invoice_number == "RC928"
    assert candidate.buyer.tax_id == "1092300098712"
