import pytest


@pytest.fixture(autouse=True)
def api_keys(monkeypatch):
    monkeypatch.setenv('V2_API_KEYS','test-key-a, test-key-b')
