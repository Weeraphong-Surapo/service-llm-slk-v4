from app.statement import BankStatementData, BankTransaction
from app.statement_accounting import evaluate_statement_accounting


def _provenance(value: str, bbox: dict[str, float]) -> dict[str, object]:
    return {"source": "ocr", "evidence": value, "bbox": bbox}


def _transaction(
    *,
    page_number: int,
    date: str = "01-01-25",
    debit: float | None = None,
    credit: float | None = None,
    balance: float,
    bbox: dict[str, float] | None = None,
) -> BankTransaction:
    box = bbox or {"x": 1.0, "y": 1.0}
    amount = debit if debit is not None else credit
    direction = "debit" if debit is not None else "credit"
    return BankTransaction(
        page_number=page_number,
        date=date,
        debit=debit,
        credit=credit,
        balance=balance,
        field_provenance={
            "date": _provenance(date, box),
            direction: _provenance(f"{amount:.2f}", box),
            "balance": _provenance(f"{balance:.2f}", box),
        },
    )


def test_reconciles_explicit_opening_and_closing_balances():
    statement = BankStatementData(
        opening_balance=100.0,
        closing_balance=115.0,
        transactions=[_transaction(page_number=1, credit=15.0, balance=115.0)],
    )

    result = evaluate_statement_accounting(statement)

    assert result.exceptions == []
    assert result.review_required is False


def test_reports_explicit_opening_balance_that_does_not_match_first_transaction():
    statement = BankStatementData(
        opening_balance=100.0,
        transactions=[_transaction(page_number=1, credit=15.0, balance=114.0)],
    )

    result = evaluate_statement_accounting(statement)

    assert [(exception.code, exception.row_index, exception.field) for exception in result.exceptions] == [
        ("opening_balance_reconciliation_failed", 0, "opening_balance")
    ]


def test_reports_explicit_closing_balance_that_does_not_match_last_transaction():
    statement = BankStatementData(
        opening_balance=100.0,
        closing_balance=114.0,
        transactions=[_transaction(page_number=1, credit=15.0, balance=115.0)],
    )

    result = evaluate_statement_accounting(statement)

    assert [(exception.code, exception.row_index, exception.field) for exception in result.exceptions] == [
        ("closing_balance_reconciliation_failed", 0, "closing_balance")
    ]


def test_does_not_reconcile_closing_balance_without_last_balance_evidence():
    statement = BankStatementData(
        closing_balance=114.0,
        transactions=[BankTransaction(page_number=1, date="01-01-25", credit=15.0, balance=115.0)],
    )

    result = evaluate_statement_accounting(statement)

    assert result.exceptions == []


def test_reports_only_a_proven_page_transition_continuity_break_as_possible_missing_row():
    statement = BankStatementData(
        opening_balance=100.0,
        transactions=[
            _transaction(page_number=1, debit=10.0, balance=90.0),
            _transaction(page_number=2, debit=10.0, balance=70.0),
        ],
    )

    result = evaluate_statement_accounting(statement)

    assert [(exception.code, exception.row_index, exception.field) for exception in result.exceptions] == [
        ("page_transition_continuity_failed", 1, "balance"),
        ("possible_missing_transaction_row", 1, "balance"),
    ]


def test_does_not_claim_a_missing_row_without_ocr_evidence():
    statement = BankStatementData(
        opening_balance=100.0,
        transactions=[
            _transaction(page_number=1, debit=10.0, balance=90.0),
            BankTransaction(page_number=2, date="02-01-25", debit=10.0, balance=70.0),
        ],
    )

    result = evaluate_statement_accounting(statement)

    assert result.exceptions == []


def test_reports_duplicate_only_when_the_same_ocr_source_row_is_repeated():
    bbox = {"x": 1.0, "y": 100.0}
    statement = BankStatementData(
        opening_balance=100.0,
        transactions=[
            _transaction(page_number=1, debit=10.0, balance=90.0, bbox=bbox),
            _transaction(page_number=1, debit=10.0, balance=90.0, bbox=bbox),
        ],
    )

    result = evaluate_statement_accounting(statement)

    assert [(exception.code, exception.row_index, exception.field) for exception in result.exceptions] == [
        ("duplicate_transaction", 1, None)
    ]


def test_does_not_flag_equal_transactions_from_distinct_ocr_rows_as_duplicates():
    statement = BankStatementData(
        opening_balance=100.0,
        transactions=[
            _transaction(page_number=1, debit=10.0, balance=90.0, bbox={"x": 1.0, "y": 100.0}),
            _transaction(page_number=1, debit=10.0, balance=90.0, bbox={"x": 1.0, "y": 120.0}),
        ],
    )

    result = evaluate_statement_accounting(statement)

    assert result.exceptions == []
