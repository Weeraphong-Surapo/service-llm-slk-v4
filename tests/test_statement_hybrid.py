from io import BytesIO

from PIL import Image
import pytest

from app.statement import extract_bank_statement_hybrid, transaction_row_crops
from app.schemas import BoundingBox, PageResult, Point, TextBlock
from app.vlm import VLMExtractionError


def test_transaction_row_crops_keep_rows_separate():
    def block(text: str, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [
        block("01-02-25", 190, 564), block("369,685.00", 658, 570), block("369,931.72", 833, 575),
        block("20-02-25", 188, 595), block("369,685.00", 617, 602), block("246.72", 861, 605),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    rows = transaction_row_crops(page)

    assert len(rows) == 2
    assert rows[0].y_start < rows[0].y_end <= rows[1].y_start


def test_hybrid_extraction_isolates_page_images_and_merges_vlm_text_with_ocr_amounts():
    def page(number: int, date: str, amount: str, balance: str) -> PageResult:
        def block(text: str, x: float) -> TextBlock:
            box = BoundingBox(points=[Point(x=x, y=500), Point(x=x + 10, y=500), Point(x=x + 10, y=510), Point(x=x, y=510)])
            return TextBlock(text=text, confidence=0.99, bounding_box=box)
        blocks = [block(date, 190), block("09:00", 280), block("โอนเงิน", 340), block(amount, 650), block(balance, 850)]
        return PageResult(page_number=number, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    class Vision:
        def __init__(self):
            self.row_colours = []

        def extract_transaction_text(self, image_bytes: bytes):
            with Image.open(BytesIO(image_bytes)) as row:
                self.row_colours.append(row.getpixel((0, 0)))
            return {
                "description": "first page transfer" if len(self.row_colours) == 1 else "second page transfer",
                "teller_no": "T-001" if len(self.row_colours) == 1 else "T-002",
            }

    vision = Vision()
    document = extract_bank_statement_hybrid(
        [page(1, "01-01-25", "100.00", "900.00"), page(2, "02-01-25", "200.00", "700.00")],
        {1: Image.new("RGB", (1000, 800), "red"), 2: Image.new("RGB", (1000, 800), "blue")},
        vision,
    )

    assert [(tx.date, tx.debit, tx.balance) for tx in document.data.transactions] == [("01-01-25", 100.0, 900.0), ("02-01-25", 200.0, 700.0)]
    assert [tx.description for tx in document.data.transactions] == ["โอนเงิน", "โอนเงิน"]
    assert vision.row_colours == []
    assert [tx.teller_no for tx in document.data.transactions] == [None, None]
    assert [tx.review_required for tx in document.data.transactions] == [True, False]
    assert [tx.exception_codes for tx in document.data.transactions] == [["opening_balance_unverifiable"], []]


def test_hybrid_extraction_marks_transaction_for_review_when_reconciliation_fails():
    def block(text: str, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [
        block("01-01-25", 190, 500), block("100.00", 650, 500), block("900.00", 850, 500),
        block("02-01-25", 190, 550), block("200.00", 650, 550), block("800.00", 850, 550),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    class Vision:
        def extract_transaction_text(self, image_bytes: bytes):
            return {
                "status": "ok",
                "fields": {"description": "โอนเงิน", "teller_no": "T-001"},
                "uncertain_fields": [],
                "reason": None,
            }

    document = extract_bank_statement_hybrid([page], {1: Image.new("RGB", (1000, 800), "white")}, Vision())

    assert [tx.review_required for tx in document.data.transactions] == [True, True]
    assert "transaction_review_required" in document.warnings


def test_hybrid_assigns_evaluator_codes_after_collecting_all_rows():
    def block(text: str, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [
        block("01-01-25", 190, 500), block("100.00", 650, 500), block("900.00", 850, 500),
        block("02-01-25", 190, 550), block("200.00", 650, 550), block("800.00", 850, 550),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    class Vision:
        def __init__(self):
            self.calls = 0

        def extract_transaction_text(self, image_bytes: bytes) -> dict[str, str | None]:
            self.calls += 1
            return {
                "status": "ok",
                "fields": {"description": "reviewed transfer", "teller_no": "T-001"},
                "uncertain_fields": [],
                "reason": None,
            }

    vision = Vision()
    document = extract_bank_statement_hybrid([page], {1: Image.new("RGB", (1000, 800), "white")}, vision)

    assert vision.calls == 1
    assert [transaction.exception_codes for transaction in document.data.transactions] == [
        ["opening_balance_unverifiable"],
        ["balance_reconciliation_failed"],
    ]
    assert [transaction.review_required for transaction in document.data.transactions] == [True, True]


def test_hybrid_extraction_marks_transaction_for_review_when_vlm_fails():
    def block(text: str, x: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=500), Point(x=x + 10, y=500), Point(x=x + 10, y=510), Point(x=x, y=510)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [block("01-01-25", 190), block("โอนเงิน", 340), block("100.00", 650), block("900.00", 850)]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    class FailingVision:
        def extract_transaction_text(self, image_bytes: bytes):
            raise RuntimeError("local VLM unavailable")

    document = extract_bank_statement_hybrid([page], {1: Image.new("RGB", (1000, 800), "white")}, FailingVision())

    assert document.data.transactions[0].review_required is True
    assert document.data.transactions[0].exception_codes == ["opening_balance_unverifiable"]


def test_hybrid_marks_vlm_timeout_with_non_pii_exception_code():
    def block(text: str, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [
        block("01-01-25", 190, 500), block("100.00", 650, 500), block("900.00", 850, 500),
        block("02-01-25", 190, 550), block("200.00", 650, 550), block("800.00", 850, 550),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    class TimedOutVision:
        def extract_transaction_text(self, image_bytes: bytes):
            raise TimeoutError("connection timed out")

    document = extract_bank_statement_hybrid(
        [page], {1: Image.new("RGB", (1000, 800), "white")}, TimedOutVision()
    )

    assert document.data.transactions[1].review_required is True
    assert "vlm_timeout" in document.data.transactions[1].exception_codes


@pytest.mark.parametrize(
    ("vision_result", "expected_code"),
    [
        (
            {
                "status": "unreadable",
                "fields": {"description": None, "teller_no": None},
                "uncertain_fields": ["description", "teller_no"],
                "reason": "unreadable",
            },
            "vlm_unreadable_output",
        ),
        (VLMExtractionError("vlm_invalid_json"), "vlm_invalid_json"),
    ],
)
def test_hybrid_marks_unreadable_or_invalid_vlm_output_for_review(vision_result, expected_code):
    def block(text: str, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [
        block("01-01-25", 190, 500), block("100.00", 650, 500), block("900.00", 850, 500),
        block("02-01-25", 190, 550), block("200.00", 650, 550), block("800.00", 850, 550),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    class Vision:
        def extract_transaction_text(self, image_bytes: bytes):
            if isinstance(vision_result, Exception):
                raise vision_result
            return vision_result

    document = extract_bank_statement_hybrid(
        [page], {1: Image.new("RGB", (1000, 800), "white")}, Vision()
    )

    assert document.data.transactions[1].review_required is True
    assert expected_code in document.data.transactions[1].exception_codes


def test_hybrid_propagates_first_opening_and_last_closing_summary_balances():
    def page(number: int, blocks: list[tuple[str, float, float]]) -> PageResult:
        text_blocks = [
            TextBlock(
                text=text,
                confidence=0.99,
                bounding_box=BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]),
            )
            for text, x, y in blocks
        ]
        return PageResult(page_number=number, extracted_text="\n".join(block.text for block in text_blocks), text_blocks=text_blocks, bounding_boxes=[block.bounding_box for block in text_blocks], confidence=0.99)

    first = page(1, [("ยอดยกมา", 337, 300), ("100.00", 861, 300), ("01-01-25", 190, 500), ("รับโอนเงิน", 340, 500), ("15.00", 650, 500), ("115.00", 850, 500)])
    last = page(2, [("02-01-25", 190, 500), ("รับโอนเงิน", 340, 500), ("5.00", 650, 500), ("120.00", 850, 500), ("ยอดยกไป", 954, 700), ("120.00", 1408, 700)])

    class Vision:
        def extract_transaction_text(self, image_bytes: bytes):
            raise AssertionError("numeric rows should not need VLM extraction")

    document = extract_bank_statement_hybrid(
        [first, last],
        {1: Image.new("RGB", (1000, 800), "white"), 2: Image.new("RGB", (1000, 800), "white")},
        Vision(),
    )

    assert (document.data.opening_balance, document.data.closing_balance) == (100.0, 120.0)
    assert [transaction.exception_codes for transaction in document.data.transactions] == [[], []]
