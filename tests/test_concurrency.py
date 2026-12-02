from __future__ import annotations

import io
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.engine import gpu_diagnostics
from app.limits import DocumentAdmissionController
from app.main import app
from app.vlm import LocalVisionExtractor


def test_settings_validate_document_and_vlm_concurrency_are_positive():
    with pytest.raises(ValueError, match="OCR_DOCUMENT_CONCURRENCY"):
        Settings(document_concurrency=0).validate()

    with pytest.raises(ValueError, match="VLM_CONCURRENCY"):
        Settings(vlm_concurrency=0).validate()


def test_document_admission_rejects_when_all_document_slots_are_busy():
    admission = DocumentAdmissionController(concurrency=1)

    with admission.acquire():
        assert admission.try_acquire() is False

    assert admission.try_acquire() is True
    admission.release()


def test_ocr_endpoint_returns_429_when_document_admission_is_full():
    image = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(image, format="PNG")

    with TestClient(app) as client:
        app.state.ocr_provider = type("ReadyProvider", (), {"ready": True, "error": None})()
        app.state.document_admission = DocumentAdmissionController(concurrency=1)
        assert app.state.document_admission.try_acquire()
        try:
            response = client.post(
                "/api/v1/ocr",
                files={"file": ("input.png", image.getvalue(), "image/png")},
            )
        finally:
            app.state.document_admission.release()

    assert response.status_code == 429
    assert response.json()["detail"] == "Document processing capacity is exhausted"


def test_vlm_extractor_limits_calls_with_the_supplied_shared_semaphore(monkeypatch):
    semaphore = threading.BoundedSemaphore(1)
    extractor = LocalVisionExtractor("http://ollama:11434", "qwen2.5vl:7b", semaphore=semaphore)
    entered_request = threading.Event()
    second_request = threading.Event()
    allow_request = threading.Event()
    request_count = 0
    count_lock = threading.Lock()

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"message": {"content": "{\\"status\\": \\"ok\\", \\"fields\\": {\\"description\\": null, \\"teller_no\\": null}, \\"uncertain_fields\\": [], \\"reason\\": null}"}}'

    def urlopen(*_args, **_kwargs):
        nonlocal request_count
        with count_lock:
            request_count += 1
            if request_count == 2:
                second_request.set()
        entered_request.set()
        assert allow_request.wait(timeout=1)
        return FakeResponse()

    monkeypatch.setattr("app.vlm.urllib.request.urlopen", urlopen)
    first = threading.Thread(target=extractor.extract_transaction_text, args=(b"one",))
    second = threading.Thread(target=extractor.extract_transaction_text, args=(b"two",))

    first.start()
    assert entered_request.wait(timeout=1)
    second.start()
    assert not second_request.wait(timeout=0.1)
    allow_request.set()
    first.join(timeout=1)
    second.join(timeout=1)
    assert not first.is_alive()
    assert not second.is_alive()


def test_gpu_diagnostics_reports_only_numeric_memory_metrics(monkeypatch):
    class Completed:
        stdout = "123, 456\n"

    monkeypatch.setattr("app.engine.subprocess.run", lambda *args, **kwargs: Completed())

    diagnostics = gpu_diagnostics("gpu:0")

    assert diagnostics["memory_used_mb"] == 123
    assert diagnostics["memory_total_mb"] == 456
    assert "GPU-uuid" not in str(diagnostics)


def test_gpu_diagnostics_keeps_health_available_when_nvidia_smi_is_unavailable(monkeypatch):
    def missing(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr("app.engine.subprocess.run", missing)

    diagnostics = gpu_diagnostics("gpu:0")

    assert diagnostics["memory_used_mb"] is None
    assert diagnostics["memory_total_mb"] is None
