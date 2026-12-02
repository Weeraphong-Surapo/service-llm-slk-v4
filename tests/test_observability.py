from __future__ import annotations

import json

from PIL import Image

from app.observability import StatementJobObservability
from app.main import _process_document
from app.schemas import (
    BoundingBox,
    DocumentType,
    ModelInformation,
    PageResult,
    Point,
    ResponseSchema,
    ResponseType,
    TextBlock,
)


def test_statement_observability_emits_privacy_safe_structured_completion_log(caplog):
    observability = StatementJobObservability(job_id="job-correlation-id")
    observability.add_stage_duration("render", 0.01)
    observability.add_stage_duration("ocr", 0.02)
    observability.add_stage_duration("layout", 0.03)
    observability.add_stage_duration("reconciliation", 0.04)
    observability.add_stage_duration("vlm", 0.05)
    observability.record_vlm_call()

    with caplog.at_level("INFO"):
        observability.log_completion(
            page_count=2,
            transaction_count=3,
            exception_count=1,
            review_count=1,
        )

    payload = json.loads(caplog.records[-1].message)
    assert payload == {
        "event": "statement_pipeline_completed",
        "job_id": "job-correlation-id",
        "stage_durations_seconds": {
            "render": 0.01,
            "ocr": 0.02,
            "layout": 0.03,
            "reconciliation": 0.04,
            "vlm": 0.05,
        },
        "counts": {
            "pages": 2,
            "transactions": 3,
            "exceptions": 1,
            "vlm_calls": 1,
            "autopost": 0,
            "review": 1,
        },
    }
    serialized = caplog.records[-1].message
    for forbidden in ("account_number", "description", "debit", "credit", "balance", "evidence"):
        assert forbidden not in serialized


def test_statement_processing_logs_correlated_stage_metrics_and_counts(monkeypatch, tmp_path, caplog):
    def block(text: str, x: float, y: float) -> TextBlock:
        bounding_box = BoundingBox(
            points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
        )
        return TextBlock(text=text, confidence=0.99, bounding_box=bounding_box)

    blocks = [
        block("01-01-25", 190, 500), block("100.00", 650, 500), block("900.00", 850, 500),
        block("02-01-25", 190, 550), block("200.00", 650, 550), block("800.00", 850, 550),
    ]
    page = PageResult(
        page_number=1,
        extracted_text="\n".join(item.text for item in blocks),
        text_blocks=blocks,
        bounding_boxes=[item.bounding_box for item in blocks],
        confidence=0.99,
    )
    image = Image.new("RGB", (1000, 800), "white")
    monkeypatch.setattr("app.main.iter_document_pages", lambda *args: iter([(1, image)]))

    class Provider:
        def recognize(self, _, page_number: int) -> PageResult:
            return page

        def model_information(self) -> ModelInformation:
            return ModelInformation(detection_model="det", recognition_model="rec", device="test")

    class Vision:
        def __init__(self, *_):
            pass

        def extract_transaction_text(self, _):
            return {
                "status": "ok",
                "fields": {"description": "private transaction", "teller_no": "private teller"},
                "uncertain_fields": [],
                "reason": None,
            }

    monkeypatch.setattr("app.main.LocalVisionExtractor", Vision)
    path = tmp_path / "statement.png"
    path.write_bytes(b"temporary")

    with caplog.at_level("INFO"):
        _process_document(
            Provider(), path, "image", DocumentType.bank_statement, ResponseType.json,
            ResponseSchema.bank_statement_v1, None, job_id="correlated-job",
        )

    payload = json.loads(caplog.records[-1].message)
    assert payload["job_id"] == "correlated-job"
    assert set(payload["stage_durations_seconds"]) == {"render", "ocr", "layout", "reconciliation", "vlm"}
    assert all(duration >= 0 for duration in payload["stage_durations_seconds"].values())
    assert payload["counts"] == {
        "pages": 1,
        "transactions": 2,
        "exceptions": 2,
        "vlm_calls": 1,
        "autopost": 0,
        "review": 2,
    }
    assert "private transaction" not in caplog.records[-1].message
    assert "private teller" not in caplog.records[-1].message
