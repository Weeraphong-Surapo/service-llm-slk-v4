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


def test_scb_profile_extracts_coordinate_columns_and_opening_balance_with_provenance():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("Siam Commercial Bank", 20, 40),
                    _block("ยอดเงินคงเหลือยกมา (BALANCE BROUGHT FORWARD)", 178, 535),
                    _block("1,000.00", 957, 533),
                    _block("08/01/25", 20, 574),
                    _block("09:15", 108, 574),
                    _block("TRF", 190, 574),
                    _block("SCB EASY", 260, 574),
                    _block("123456", 345, 574),
                    _block("100.00", 560, 574),
                    _block("900.00", 957, 574),
                    _block("Transfer to savings", 1230, 574),
                ]
            )
        ]
    )

    transaction = document.data.transactions[0]
    assert document.data.bank.code == "SCB"
    assert document.data.opening_balance == 1000.0
    assert document.data.field_provenance["opening_balance"]["confidence"] == 0.99
    assert (transaction.date, transaction.time, transaction.teller_no, transaction.cheque_no) == ("08/01/25", "09:15", "TRF", "123456")
    assert (transaction.channel, transaction.description) == ("SCB EASY", "Transfer to savings")
    assert (transaction.debit, transaction.credit, transaction.balance) == (100.0, None, 900.0)
    assert set(transaction.field_provenance) == {"date", "time", "teller_no", "channel", "cheque_no", "debit", "balance", "description"}
    assert {field: value["confidence"] for field, value in transaction.field_provenance.items()} == {
        "date": 0.99,
        "time": 0.99,
        "teller_no": 0.99,
        "channel": 0.99,
        "cheque_no": 0.99,
        "debit": 0.99,
        "balance": 0.99,
        "description": 0.99,
    }
    assert transaction.exception_codes == []


def test_scb_profile_keeps_a_merged_balance_and_description_on_its_closest_date_row():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("Siam Commercial Bank", 20, 40),
                    _block("ยอดเงินคงเหลือยกมา (BALANCE BROUGHT FORWARD)", 178, 535),
                    _block("7,075.78", 957, 533),
                    _block("08/01/25", 19, 574),
                    _block("10:00", 106, 574),
                    _block("200.00", 589, 575),
                    _block("6,875.78เดอะมอลล์ ทาพระ", 958, 575),
                    _block("3,000.00", 767, 610),
                    _block("9,875.78กลิกรไทย (KBANK)", 959, 611),
                    _block("08/01/25", 18, 613),
                    _block("10:12", 109, 614),
                ]
            )
        ]
    )

    assert [(transaction.debit, transaction.credit, transaction.balance, transaction.description) for transaction in document.data.transactions] == [
        (200.0, None, 6875.78, "เดอะมอลล์ ทาพระ"),
        (None, 3000.0, 9875.78, "กลิกรไทย (KBANK)"),
    ]


def test_non_scb_bank_keeps_kbank_coordinate_profile():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("KASIKORNBANK", 20, 40),
                    _block("01-01-25", 190, 500),
                    _block("โอนเงิน", 340, 500),
                    _block("100.00", 650, 500),
                    _block("900.00", 850, 500),
                ]
            )
        ]
    )

    transaction = document.data.transactions[0]
    assert (transaction.debit, transaction.credit, transaction.balance) == (100.0, None, 900.0)
    assert transaction.description == "โอนเงิน"


def test_bbl_profile_extracts_header_opening_balance_and_coordinate_columns_with_provenance():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("Bangkok Bank", 20, 40),
                    _block("1aruที่บัญชี/AccountNo.245-0-32044-1", 191, 707),
                    _block("01/01/2025 - 12/03/2025", 1179, 362),
                    _block("01/01 B/F", 189, 878),
                    _block("74,981.67", 1055, 877),
                    _block("08/01", 188, 904),
                    _block("SMART", 264, 905),
                    _block("83,728.00", 811, 902),
                    _block("158,709.67", 1046, 903),
                    _block("Auto", 1196, 903),
                    _block("SCBTX7627 THAI UNION", 1285, 898),
                ]
            )
        ]
    )

    transaction = document.data.transactions[0]
    assert document.data.bank.code == "BBL"
    assert (document.data.account_number, document.data.period_start, document.data.period_end) == (
        "245-0-32044-1",
        "01/01/2025",
        "12/03/2025",
    )
    assert document.data.opening_balance == 74981.67
    assert (transaction.date, transaction.description, transaction.cheque_no, transaction.channel) == (
        "08/01",
        "SMART SCBTX7627 THAI UNION",
        None,
        "Auto",
    )
    assert (transaction.debit, transaction.credit, transaction.balance) == (None, 83728.0, 158709.67)
    assert transaction.evidence == [
        "08/01",
        "SMART",
        "83,728.00",
        "158,709.67",
        "Auto",
        "SCBTX7627 THAI UNION",
    ]
    assert set(document.data.field_provenance) == {
        "account_number",
        "period_start",
        "period_end",
        "opening_balance",
    }
    assert set(transaction.field_provenance) == {
        "date",
        "description",
        "credit",
        "balance",
        "channel",
    }
    assert transaction.exception_codes == []


def test_bbl_profile_excludes_blocks_left_of_the_date_column_from_row_evidence():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("Bangkok Bank", 20, 40),
                    _block("08/01", 188, 904),
                    _block("stray OCR", 2, 909),
                    _block("SMART", 264, 905),
                    _block("83,728.00", 811, 902),
                    _block("158,709.67", 1046, 903),
                ]
            )
        ]
    )

    assert document.data.transactions[0].evidence == ["08/01", "SMART", "83,728.00", "158,709.67"]


def test_bbl_profile_marks_a_proven_balance_reconciliation_failure_for_review():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("Bangkok Bank", 20, 40),
                    _block("01/01 B/F", 189, 878),
                    _block("1,000.00", 1055, 877),
                    _block("08/01", 188, 904),
                    _block("CASH WITHDRAW", 264, 905),
                    _block("100.00", 654, 902),
                    _block("950.00", 1046, 903),
                ]
            )
        ]
    )

    transaction = document.data.transactions[0]
    assert transaction.exception_codes == ["balance_reconciliation_failed", "opening_balance_reconciliation_failed"]
    assert transaction.review_required is True
    assert document.warnings == ["transaction_review_required"]


def test_ktb_profile_extracts_account_opening_balance_and_coordinate_columns_with_provenance():
    document = extract_bank_statement_layout(
        [
            _page(
                [
                    _block("Krungthai", 198, 93),
                    _block("169-0-04045-9", 1245, 203),
                    _block("ยอดยกมา", 351, 702),
                    _block("5,978.12", 1182, 702),
                    _block("07/01/2568", 21, 740),
                    _block("PBSDT", 133, 740),
                    _block("TR fr 1690140305", 292, 740),
                    _block("CHQ001", 514, 740),
                    _block("13,375.36", 738, 740),
                    _block("0.00", 1020, 740),
                    _block("19,353.48", 1169, 740),
                    _block("183", 1293, 740),
                    _block("ITBANK", 1361, 740),
                    _block("07/01/2568", 21, 770),
                    _block("PBSWT", 133, 770),
                    _block("TR to 1690047291", 292, 770),
                    _block("18,353.48", 738, 770),
                    _block("0.00", 1020, 770),
                    _block("1,000.00", 1169, 770),
                    _block("183", 1293, 770),
                    _block("ITBANK", 1361, 770),
                ]
            )
        ]
    )

    first, second = document.data.transactions
    assert document.data.bank.code == "KTB"
    assert document.data.account_number == "169-0-04045-9"
    assert document.data.opening_balance == 5978.12
    assert (first.date, first.teller_no, first.description, first.credit, first.balance) == (
        "07/01/2568", "PBSDT", "TR fr 1690140305", 13375.36, 19353.48
    )
    assert (second.date, second.teller_no, second.description, second.debit, second.balance) == (
        "07/01/2568", "PBSWT", "TR to 1690047291", 18353.48, 1000.0
    )
    assert (first.channel, first.cheque_no) == ("ITBANK", "CHQ001")
    assert set(document.data.field_provenance) == {"account_number", "opening_balance"}
    assert set(first.field_provenance) == {"date", "teller_no", "description", "cheque_no", "credit", "balance", "channel"}
    assert first.exception_codes == []
    assert second.exception_codes == []
    assert document.warnings == []
