import json

from PIL import Image
import pytest

from app.vlm import LocalVisionExtractor, VLMExtractionError, crop_transaction_row


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"message": {"content": json.dumps({
            "status": "ok",
            "fields": {"description": "Transfer", "teller_no": "KTB 0198"},
            "uncertain_fields": [],
            "reason": None,
        })}}).encode()


def test_local_vision_extractor_returns_transaction_text(monkeypatch):
    monkeypatch.setattr("app.vlm.urllib.request.urlopen", lambda request, timeout: FakeResponse())

    result = LocalVisionExtractor("http://ollama:11434", "qwen2.5vl:7b").extract_transaction_text(b"png-bytes")

    assert result.model_dump() == {
        "status": "ok",
        "fields": {"description": "Transfer", "teller_no": "KTB 0198"},
        "uncertain_fields": [],
        "reason": None,
    }


def test_local_vision_extractor_converts_invalid_json_to_non_pii_code(monkeypatch):
    class InvalidJsonResponse(FakeResponse):
        def read(self):
            return json.dumps({"message": {"content": "not-json"}}).encode()

    monkeypatch.setattr("app.vlm.urllib.request.urlopen", lambda request, timeout: InvalidJsonResponse())

    with pytest.raises(VLMExtractionError, match="vlm_invalid_json") as error:
        LocalVisionExtractor("http://ollama:11434", "qwen2.5vl:7b").extract_transaction_text(b"png-bytes")

    assert error.value.code == "vlm_invalid_json"


def test_local_vision_extractor_converts_timeout_to_non_pii_code(monkeypatch):
    def timeout(*_args, **_kwargs):
        raise TimeoutError("network details must not escape")

    monkeypatch.setattr("app.vlm.urllib.request.urlopen", timeout)

    with pytest.raises(VLMExtractionError, match="vlm_timeout") as error:
        LocalVisionExtractor("http://ollama:11434", "qwen2.5vl:7b").extract_transaction_text(b"png-bytes")

    assert error.value.code == "vlm_timeout"


def test_local_vision_extractor_rejects_response_outside_strict_schema(monkeypatch):
    class ExtraFieldResponse(FakeResponse):
        def read(self):
            return json.dumps({"message": {"content": json.dumps({
                "status": "ok",
                "fields": {"description": "Transfer", "teller_no": None, "leak": "unexpected"},
                "uncertain_fields": [],
                "reason": None,
            })}}).encode()

    monkeypatch.setattr("app.vlm.urllib.request.urlopen", lambda request, timeout: ExtraFieldResponse())

    with pytest.raises(VLMExtractionError, match="vlm_invalid_response") as error:
        LocalVisionExtractor("http://ollama:11434", "qwen2.5vl:7b").extract_transaction_text(b"png-bytes")

    assert error.value.code == "vlm_invalid_response"


def test_crop_transaction_row_uses_full_width_and_requested_y_bounds():
    image = Image.new("RGB", (100, 200), "white")

    crop = crop_transaction_row(image, 20, 80)

    assert crop.size == (100, 60)
