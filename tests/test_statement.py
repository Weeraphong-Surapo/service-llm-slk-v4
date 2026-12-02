from app.statement import extract_bank_statement, extract_bank_statement_layout
from app.schemas import BoundingBox, PageResult, Point, TextBlock


def _page(number: int, text: str) -> PageResult:
    block = TextBlock(
        text=text,
        confidence=0.99,
        bounding_box=BoundingBox(points=[Point(x=0, y=0), Point(x=1, y=0), Point(x=1, y=1), Point(x=0, y=1)]),
    )
    return PageResult(page_number=number, extracted_text=text, text_blocks=[block], bounding_boxes=[block.bounding_box], confidence=0.99)


def test_extracts_statement_header_and_transaction_amounts():
    page = _page(
        1,
        """เลขที่บัญชีเงินฝาก
006-2-49167-1
รอบระหว่างวันที่
01/02/2025 - 30/06/2025
13-02-25
17:35
ฝากด้วยเช็อค
369,685.00
369,931.72
K PLUS SME
20-02-25
09:56
โอนเงิน
369,685.00
246.72
K PLUS SME""",
    )

    document = extract_bank_statement([page])

    assert document.data.account_number == "006-2-49167-1"
    assert document.data.period_start == "01/02/2025"
    assert document.data.period_end == "30/06/2025"
    assert len(document.data.transactions) == 2
    assert document.data.transactions[0].credit == 369685.0
    assert document.data.transactions[0].balance == 369931.72
    assert document.data.transactions[1].debit == 369685.0
    assert document.data.transactions[1].balance == 246.72


def test_classifies_received_transfer_as_credit_not_debit():
    page = _page(
        1,
        """27-02-25
02:21
รับโอนเงินอัตโนมัติ
847,800.04
848,046.76
โอนเข้า/หักบัญชีอัตโนมัติ""",
    )

    transaction = extract_bank_statement([page]).data.transactions[0]

    assert transaction.credit == 847800.04
    assert transaction.debit is None


def test_layout_parser_uses_columns_when_balance_is_merged_with_channel():
    def block(text: str, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [
        block("เลขที่บัญชี", 966, 236), block("006-2-49167-1", 1093, 237),
        block("รอบระหว่าง", 964, 274), block("01/02/2025- 30/06/2025", 1094, 273),
        block("13-02-25", 190, 564), block("17:35", 280, 565), block("ฝากด้วยเช็อค", 340, 566),
        block("369,685.00", 658, 570), block("369,931.72", 833, 575), block("K PLUS SME", 921, 574),
        block("20-02-25", 188, 595), block("09:56", 277, 595), block("โอนเงิน", 338, 596),
        block("369,685.00", 617, 602), block("246.72K PLUS SME", 861, 605),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    document = extract_bank_statement_layout([page])

    assert document.data.account_number == "006-2-49167-1"
    assert document.data.period_start == "01/02/2025"
    assert document.data.period_end == "30/06/2025"
    assert len(document.data.transactions) == 2
    assert document.data.transactions[1].debit == 369685.0
    assert document.data.transactions[1].balance == 246.72
    assert document.data.transactions[1].channel == "K PLUS SME"


def test_layout_parser_preserves_exact_ocr_field_provenance():
    def block(text: str, confidence: float, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=confidence, bounding_box=box)

    date = block("13-02-25", 0.91, 190, 564)
    amount = block("369,685.00", 0.82, 658, 570)
    balance = block("369,931.72K PLUS SME", 0.73, 833, 575)
    blocks = [date, block("โอนเงิน", 0.64, 340, 566), amount, balance]
    page = PageResult(
        page_number=1,
        extracted_text="\n".join(item.text for item in blocks),
        text_blocks=blocks,
        bounding_boxes=[item.bounding_box for item in blocks],
        confidence=0.99,
    )

    transaction = extract_bank_statement_layout([page]).data.transactions[0]

    assert transaction.field_provenance == {
        "date": {
            "source": "ocr",
            "confidence": 0.91,
            "evidence": "13-02-25",
            "bbox": date.bounding_box.model_dump(),
        },
        "debit": {
            "source": "ocr",
            "confidence": 0.82,
            "evidence": "369,685.00",
            "bbox": amount.bounding_box.model_dump(),
        },
        "balance": {
            "source": "ocr",
            "confidence": 0.73,
            "evidence": "369,931.72K PLUS SME",
            "bbox": balance.bounding_box.model_dump(),
        },
    }


def test_layout_parser_marks_low_confidence_ocr_field_for_review():
    def block(text: str, confidence: float, x: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=500), Point(x=x + 10, y=500), Point(x=x + 10, y=510), Point(x=x, y=510)])
        return TextBlock(text=text, confidence=confidence, bounding_box=box)

    blocks = [
        block("01-01-25", 0.99, 190),
        block("โอนเงิน", 0.99, 340),
        block("100.00", 0.99, 650),
        block("900.00", 0.79, 850),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    document = extract_bank_statement_layout(
        [page],
        ocr_confidence_thresholds={"date": 0.80, "debit": 0.80, "credit": 0.80, "balance": 0.80},
    )

    transaction = document.data.transactions[0]
    assert transaction.exception_codes == ["opening_balance_unverifiable", "low_ocr_confidence"]
    assert transaction.review_required is True
    assert document.warnings == ["transaction_review_required"]


def test_layout_parser_does_not_mix_same_y_rows_from_different_pages():
    def page(number: int, date: str, amount: str, balance: str) -> PageResult:
        def block(text: str, x: float) -> TextBlock:
            box = BoundingBox(points=[Point(x=x, y=500), Point(x=x + 10, y=500), Point(x=x + 10, y=510), Point(x=x, y=510)])
            return TextBlock(text=text, confidence=0.99, bounding_box=box)
        blocks = [block(date, 190), block("09:00", 280), block("โอนเงิน", 340), block(amount, 650), block(balance, 850)]
        return PageResult(page_number=number, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    document = extract_bank_statement_layout([page(1, "01-01-25", "100.00", "900.00"), page(2, "02-01-25", "200.00", "700.00")])

    assert [(tx.date, tx.debit, tx.balance) for tx in document.data.transactions] == [("01-01-25", 100.0, 900.0), ("02-01-25", 200.0, 700.0)]


def test_layout_parser_extracts_kbank_summary_balances_with_textblock_provenance_and_evaluates_them():
    def block(text: str, confidence: float, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=confidence, bounding_box=box)

    opening = block("ยอดยกมา", 0.91, 337, 300)
    opening_value = block("100.00", 0.82, 861, 300)
    closing = block("ยอดยกไป", 0.93, 954, 700)
    closing_value = block("114.00", 0.84, 1408, 700)
    blocks = [
        opening,
        opening_value,
        block("01-01-25", 0.99, 190, 500),
        block("รับโอนเงิน", 0.99, 340, 500),
        block("15.00", 0.99, 650, 500),
        block("115.00", 0.99, 850, 500),
        closing,
        closing_value,
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    document = extract_bank_statement_layout([page])

    assert document.data.opening_balance == 100.0
    assert document.data.closing_balance == 114.0
    assert document.data.field_provenance["opening_balance"] == {
        "source": "ocr",
        "confidence": 0.82,
        "evidence": "100.00",
        "bbox": opening_value.bounding_box.model_dump(),
    }
    assert document.data.field_provenance["closing_balance"] == {
        "source": "ocr",
        "confidence": 0.84,
        "evidence": "114.00",
        "bbox": closing_value.bounding_box.model_dump(),
    }
    assert document.data.transactions[0].exception_codes == ["closing_balance_reconciliation_failed"]


def test_layout_parser_leaves_summary_balances_unset_when_kbank_labels_are_absent():
    def block(text: str, x: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=500), Point(x=x + 10, y=500), Point(x=x + 10, y=510), Point(x=x, y=510)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [block("01-01-25", 190), block("รับโอนเงิน", 340), block("15.00", 650), block("115.00", 850)]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    document = extract_bank_statement_layout([page])

    assert document.data.opening_balance is None
    assert document.data.closing_balance is None
    assert document.data.field_provenance == {}


def test_layout_parser_uses_first_opening_and_last_closing_summary_across_pages():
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

    document = extract_bank_statement_layout([first, last])

    assert (document.data.opening_balance, document.data.closing_balance) == (100.0, 120.0)
    assert [transaction.exception_codes for transaction in document.data.transactions] == [[], []]
