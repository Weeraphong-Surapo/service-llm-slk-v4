import json

from PIL import Image

from app.vlm import LocalVisionExtractor, crop_transaction_row


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"message": {"content": '{"description":"Transfer","teller_no":"KTB 0198"}'}}).encode()


def test_local_vision_extractor_returns_transaction_text(monkeypatch):
    monkeypatch.setattr("app.vlm.urllib.request.urlopen", lambda request, timeout: FakeResponse())

    result = LocalVisionExtractor("http://ollama:11434", "qwen2.5vl:7b").extract_transaction_text(b"png-bytes")

    assert result == {"description": "Transfer", "teller_no": "KTB 0198"}


def test_crop_transaction_row_uses_full_width_and_requested_y_bounds():
    image = Image.new("RGB", (100, 200), "white")

    crop = crop_transaction_row(image, 20, 80)

    assert crop.size == (100, 60)
