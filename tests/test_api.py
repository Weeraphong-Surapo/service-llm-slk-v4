from __future__ import annotations

import io

from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from app.schemas import BoundingBox, ModelInformation, PageResult, Point, TextBlock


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
