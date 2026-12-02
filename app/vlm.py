from __future__ import annotations

import base64
import json
import math
import urllib.request

from PIL import Image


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
    def __init__(self, base_url: str, model: str, timeout_seconds: int = 90):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    def extract_transaction_text(self, image_bytes: bytes) -> dict[str, str | None]:
        payload = {
            "model": self.model,
            "format": "json",
            "options": {"temperature": 0},
            "stream": False,
            "messages": [{
                "role": "user",
                "content": "Return JSON only with description and teller_no for this single bank-statement transaction row. Use null for unreadable fields.",
                "images": [base64.b64encode(image_bytes).decode("ascii")],
            }],
        }
        request = urllib.request.Request(
            self.base_url + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            content = json.loads(response.read().decode("utf-8"))["message"]["content"]
        parsed = json.loads(content)
        return {"description": parsed.get("description"), "teller_no": parsed.get("teller_no")}
