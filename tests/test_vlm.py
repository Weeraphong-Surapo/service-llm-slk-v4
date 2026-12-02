import json

from app.vlm import LocalVisionExtractor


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
