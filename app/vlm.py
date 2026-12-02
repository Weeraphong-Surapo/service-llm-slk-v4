from __future__ import annotations

import base64
import json
import math
import socket
import threading
import urllib.error
import urllib.request
from typing import Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator


class VLMExtractionError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class VLMFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None
    teller_no: str | None


class VLMTransactionResponse(BaseModel):
    """Strict, PII-free envelope for a local VLM transaction-row result."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "unreadable"]
    fields: VLMFields
    uncertain_fields: list[Literal["description", "teller_no"]]
    reason: Literal["unreadable"] | None

    @model_validator(mode="after")
    def validate_status_fields(self) -> VLMTransactionResponse:
        if self.status == "ok" and (self.uncertain_fields or self.reason is not None):
            raise ValueError("ok responses cannot be uncertain or include a reason")
        if self.status == "unreadable" and (
            not self.uncertain_fields
            or self.reason != "unreadable"
            or self.fields.description is not None
            or self.fields.teller_no is not None
        ):
            raise ValueError("unreadable responses must contain only unreadable metadata")
        return self


def crop_transaction_row(image: Image.Image, y_start: float, y_end: float) -> Image.Image:
    top = max(0, round(y_start))
    bottom = image.height if math.isinf(y_end) else min(image.height, round(y_end))
    return image.crop((0, top, image.width, max(top + 1, bottom)))


def accept_transaction_row(
    *, date: str | None, previous_balance: float | None, debit: float | None,
    credit: float | None, balance: float | None, vlm_json_valid: bool,
) -> bool:
    if not vlm_json_valid or not date or balance is None:
        return False
    if previous_balance is None:
        return True
    return abs(previous_balance - (debit or 0) + (credit or 0) - balance) <= 0.01


class LocalVisionExtractor:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout_seconds: int = 90,
        semaphore: threading.BoundedSemaphore | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._semaphore = semaphore or threading.BoundedSemaphore(1)

    def extract_transaction_text(self, image_bytes: bytes) -> VLMTransactionResponse:
        with self._semaphore:
            return self._extract_transaction_text(image_bytes)

    def _extract_transaction_text(self, image_bytes: bytes) -> VLMTransactionResponse:
        payload = {
            "model": self.model,
            "format": "json",
            "options": {"temperature": 0},
            "stream": False,
            "messages": [{
                "role": "user",
                "content": (
                    "Return only this JSON schema for this single bank-statement transaction row: "
                    '{"status":"ok","fields":{"description":string|null,"teller_no":string|null},'
                    '"uncertain_fields":[],"reason":null}. '
                    "If no field is readable, return status unreadable, both fields null, uncertain_fields "
                    '["description","teller_no"], and reason "unreadable". Do not include any other keys.'
                ),
                "images": [base64.b64encode(image_bytes).decode("ascii")],
            }],
        }
        request = urllib.request.Request(
            self.base_url + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                content = json.loads(response.read().decode("utf-8"))["message"]["content"]
        except (TimeoutError, socket.timeout):
            raise VLMExtractionError("vlm_timeout") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, (TimeoutError, socket.timeout)):
                raise VLMExtractionError("vlm_timeout") from None
            raise VLMExtractionError("vlm_request_failed") from None
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
            raise VLMExtractionError("vlm_invalid_json") from None
        try:
            parsed = json.loads(content)
        except (TypeError, json.JSONDecodeError):
            raise VLMExtractionError("vlm_invalid_json") from None
        try:
            return VLMTransactionResponse.model_validate(parsed)
        except ValidationError:
            raise VLMExtractionError("vlm_invalid_response") from None
