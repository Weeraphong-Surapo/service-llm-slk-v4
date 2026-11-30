from __future__ import annotations

import numpy as np

from app.config import Settings
from app.engine import PaddleOCRProvider


def test_normalizes_current_paddleocr_result_shape():
    provider = PaddleOCRProvider(Settings(low_confidence_threshold=0.8))
    prediction = {
        "res": {
            "rec_texts": ["ใบกำกับภาษี", "VAT 7%"],
            "rec_scores": np.array([0.95, 0.70]),
            "rec_polys": np.array(
                [
                    [[1, 2], [10, 2], [10, 8], [1, 8]],
                    [[2, 10], [20, 10], [20, 18], [2, 18]],
                ]
            ),
        }
    }
    page = provider._normalize([prediction], 1)
    assert page.extracted_text == "ใบกำกับภาษี\nVAT 7%"
    assert page.confidence == 0.825
    assert page.text_blocks[0].bounding_box.points[2].x == 10
    assert page.bounding_boxes == [block.bounding_box for block in page.text_blocks]
    assert page.warnings == []


def test_unreadable_page_does_not_invent_text():
    provider = PaddleOCRProvider(Settings())
    page = provider._normalize([{"res": {"rec_texts": [], "rec_scores": []}}], 3)
    assert page.page_number == 3
    assert page.extracted_text == ""
    assert page.confidence is None
    assert page.text_blocks == []
    assert page.warnings == ["no_text_detected"]
