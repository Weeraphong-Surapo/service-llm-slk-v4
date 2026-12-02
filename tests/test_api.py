from __future__ import annotations

import io
import threading

from fastapi.testclient import TestClient
from PIL import Image

from app.main import _process_document, app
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


def _png() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (80, 40), "white").save(output, format="PNG")
    return output.getvalue()


class FakeProvider:
    ready = True
    error = None

    def model_information(self) -> ModelInformation:
        return ModelInformation(
            detection_model="PP-OCRv5_mobile_det",
            recognition_model="th_PP-OCRv5_mobile_rec",
            device="test",
        )

    def recognize(self, image, page_number: int) -> PageResult:
        box = BoundingBox(
            points=[Point(x=0, y=0), Point(x=10, y=0), Point(x=10, y=5), Point(x=0, y=5)]
        )
        block = TextBlock(text="ใบกำกับภาษี", confidence=0.99, bounding_box=box)
        return PageResult(
            page_number=page_number,
            extracted_text=block.text,
            text_blocks=[block],
            bounding_boxes=[box],
            confidence=0.99,
        )


def test_health_reports_model_unavailable_without_fabricating_success():
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json()["model_ready"] is False
        ocr = client.post("/api/v1/ocr", files={"file": ("x.png", _png(), "image/png")})
        assert ocr.status_code == 503


def test_real_multipart_api_path_with_fake_inference_boundary():
    with TestClient(app) as client:
        app.state.ocr_provider = FakeProvider()
        response = client.post(
            "/api/v1/ocr",
            data={"document_type": "tax_invoice", "prompt": "extract totals"},
            files={"file": ("thai.png", _png(), "image/png")},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["document_type"] == "tax_invoice"
        assert payload["response_type"] == "json"
        assert payload["prompt"] == "extract totals"
        assert payload["schema"] == "raw_ocr"
        assert payload["structured_data"]["schema_version"] == "1.0"
        assert payload["structured_data"]["document_type"] == "tax_invoice"
        assert payload["structured_data"]["extraction_status"] == "not_available"
        assert payload["structured_data"]["data"] is None
        assert payload["page_count"] == 1
        assert payload["pages"][0]["extracted_text"] == "ใบกำกับภาษี"
        assert len(payload["pages"][0]["bounding_boxes"][0]["points"]) == 4
        assert payload["pages"][0]["tables"] == []
        assert payload["pages"][0]["layout"] == []


def test_text_response_format():
    with TestClient(app) as client:
        app.state.ocr_provider = FakeProvider()
        response = client.post(
            "/api/v1/ocr?response_type=text",
            files={"file": ("thai.png", _png(), "image/png")},
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/plain")
        assert response.headers["x-response-type"] == "text"
        assert response.text == "Page 1\nใบกำกับภาษี"


def test_tax_invoice_response_schema_selector():
    with TestClient(app) as client:
        app.state.ocr_provider = FakeProvider()
        response = client.post(
            "/api/v1/ocr?schema=tax_invoice_v1",
            data={"document_type": "tax_invoice"},
            files={"file": ("thai.png", _png(), "image/png")},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["schema"] == "tax_invoice_v1"
        assert "text_blocks" not in payload
        assert "bounding_boxes" not in payload
        assert payload["extracted_text"] == "Page 1\nใบกำกับภาษี"
        assert payload["structured_data"]["data"] is not None
        assert payload["structured_data"]["extraction_status"] == "partial"
        assert payload["document_count"] == 1
        assert len(payload["documents"]) == 1


def test_unknown_response_schema_is_rejected():
    with TestClient(app) as client:
        app.state.ocr_provider = FakeProvider()
        response = client.post(
            "/api/v1/ocr?schema=unknown_v1",
            files={"file": ("thai.png", _png(), "image/png")},
        )
        assert response.status_code == 422


def test_invalid_signature_is_rejected():
    with TestClient(app) as client:
        app.state.ocr_provider = FakeProvider()
        response = client.post(
            "/api/v1/ocr",
            files={"file": ("fake.pdf", b"not a pdf", "application/pdf")},
        )
        assert response.status_code == 422
        assert "signature" in response.json()["detail"]


def test_bank_statement_processing_retains_image_for_hybrid_vlm_then_closes_it(monkeypatch, tmp_path):
    class TrackableImage:
        def __init__(self):
            self.image = Image.new("RGB", (1000, 800), "white")
            self.closed = False

        def __getattr__(self, name):
            return getattr(self.image, name)

        def close(self):
            self.closed = True
            self.image.close()

    def block(text: str, x: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=500), Point(x=x + 10, y=500), Point(x=x + 10, y=510), Point(x=x, y=510)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [block("01-01-25", 190), block("โอนเงิน", 340), block("100.00", 650), block("900.00", 850)]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)
    image = TrackableImage()
    monkeypatch.setattr("app.main.iter_document_pages", lambda *args: iter([(1, image)]))

    captured = {}

    class Vision:
        def __init__(self, base_url, model, semaphore=None):
            captured.update(base_url=base_url, model=model, semaphore=semaphore)

        def extract_transaction_text(self, image_bytes):
            return {"description": "VLM description", "teller_no": "T-001"}

    monkeypatch.setattr("app.main.LocalVisionExtractor", Vision)
    path = tmp_path / "statement.png"
    path.write_bytes(b"temporary")

    class StatementProvider(FakeProvider):
        def recognize(self, ignored_image, page_number):
            return page

    semaphore = threading.BoundedSemaphore(1)
    result = _process_document(
        StatementProvider(), path, "image", DocumentType.bank_statement, ResponseType.json,
        ResponseSchema.bank_statement_v1, None, vlm_semaphore=semaphore,
    )

    transaction = result.structured_data.data["transactions"][0]
    assert transaction["description"] == "โอนเงิน"
    assert transaction["teller_no"] is None
    assert captured["semaphore"] is semaphore
    assert image.closed
    assert not path.exists()
