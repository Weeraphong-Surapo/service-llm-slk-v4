from app.schemas import BoundingBox, PageResult, Point, TextBlock
from app.statement import extract_bank_statement_layout


def _block(text: str, x: float, y: float) -> TextBlock:
    box = BoundingBox(
        points=[
            Point(x=x, y=y),
            Point(x=x + 10, y=y),
            Point(x=x + 10, y=y + 10),
            Point(x=x, y=y + 10),
        ]
    )
    return TextBlock(text=text, confidence=0.99, bounding_box=box)


def _page(blocks: list[TextBlock]) -> PageResult:
    return PageResult(
        page_number=1,
        extracted_text="\n".join(block.text for block in blocks),
        text_blocks=blocks,
        bounding_boxes=[block.bounding_box for block in blocks],
        confidence=0.99,
    )


def test_layout_keeps_date_started_row_with_missing_amount_fields_for_review():
    document = extract_bank_statement_layout(
        [_page([_block("01-01-25", 190, 500), _block("โอนเงิน", 340, 500)])]
    )

    assert len(document.data.transactions) == 1
    transaction = document.data.transactions[0]
    assert transaction.date == "01-01-25"
    assert transaction.debit is None
    assert transaction.credit is None
    assert transaction.balance is None
    assert transaction.exception_codes == [
        "layout_missing_amount",
        "layout_missing_balance",
        "opening_balance_unverifiable",
        "missing_balance",
        "missing_direction",
    ]
    assert transaction.review_required is True
    assert document.warnings == ["transaction_review_required"]


def test_layout_marks_a_numeric_block_crossing_amount_balance_boundary_for_review():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("01-01-25", 190, 500),
                    _block("โอนเงิน", 340, 500),
                    _block("100.00", 785, 500),
                ]
            )
        ]
    )

    transaction = document.data.transactions[0]
    assert transaction.exception_codes == [
        "layout_column_boundary_ambiguous",
        "layout_missing_amount",
        "layout_missing_balance",
        "opening_balance_unverifiable",
        "missing_balance",
        "missing_direction",
    ]
    assert transaction.review_required is True


def test_layout_marks_overlapping_date_started_row_bounds_for_review():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("01-01-25", 190, 500),
                    _block("100.00", 650, 500),
                    _block("900.00", 850, 500),
                    _block("02-01-25", 190, 505),
                    _block("200.00", 650, 505),
                    _block("700.00", 850, 505),
                ]
            )
        ]
    )

    assert [transaction.exception_codes for transaction in document.data.transactions] == [
        ["layout_row_bounds_overlap", "opening_balance_unverifiable"],
        ["layout_row_bounds_overlap", "balance_reconciliation_failed"],
    ]
    assert [transaction.review_required for transaction in document.data.transactions] == [True, True]
