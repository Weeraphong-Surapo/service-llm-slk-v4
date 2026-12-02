"""Conservative, provenance-backed statement accounting checks."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping

from app.transaction_exceptions import (
    BLOCKING_EXCEPTION_CODES,
    TransactionEvaluation,
    TransactionException,
    _decimal,
)


ACCOUNTING_BLOCKING_EXCEPTION_CODES = frozenset(
    {
        "closing_balance_reconciliation_failed",
        "opening_balance_reconciliation_failed",
        "page_transition_continuity_failed",
        "possible_missing_transaction_row",
        "duplicate_transaction",
    }
)


def evaluate_statement_accounting(statement: Any) -> TransactionEvaluation:
    """Evaluate only accounting facts that can be supported by statement data.

    A missing-row result is intentionally a suspicion: a page-boundary balance gap
    can also originate from OCR error, and this evaluator never invents a row.
    """
    transactions = list(getattr(statement, "transactions", ()))
    exceptions: list[TransactionException] = []
    _evaluate_opening_balance(statement, transactions, exceptions)
    _evaluate_closing_balance(statement, transactions, exceptions)
    _evaluate_page_transitions(transactions, exceptions)
    _evaluate_duplicate_rows(transactions, exceptions)
    return TransactionEvaluation(
        exceptions=exceptions,
        review_required=any(
            exception.code in BLOCKING_EXCEPTION_CODES | ACCOUNTING_BLOCKING_EXCEPTION_CODES
            for exception in exceptions
        ),
    )


def _evaluate_opening_balance(
    statement: Any, transactions: list[Any], exceptions: list[TransactionException]
) -> None:
    opening_balance = _decimal(getattr(statement, "opening_balance", None))
    if opening_balance is None or not transactions:
        return
    first = transactions[0]
    if not _is_proven_opening_transaction(first):
        return
    expected = _expected_balance_from(opening_balance, first)
    if expected != _decimal(getattr(first, "balance", None)):
        exceptions.append(TransactionException("opening_balance_reconciliation_failed", 0, "opening_balance"))


def _evaluate_closing_balance(
    statement: Any, transactions: list[Any], exceptions: list[TransactionException]
) -> None:
    closing_balance = _decimal(getattr(statement, "closing_balance", None))
    if closing_balance is None or not transactions:
        return
    last_balance = _decimal(getattr(transactions[-1], "balance", None))
    if last_balance is not None and _has_ocr_evidence(transactions[-1], "balance") and last_balance != closing_balance:
        exceptions.append(
            TransactionException("closing_balance_reconciliation_failed", len(transactions) - 1, "closing_balance")
        )


def _evaluate_page_transitions(transactions: list[Any], exceptions: list[TransactionException]) -> None:
    for row_index, transaction in enumerate(transactions[1:], start=1):
        previous = transactions[row_index - 1]
        if getattr(previous, "page_number", None) == getattr(transaction, "page_number", None):
            continue
        if not _is_proven_reconciliation_pair(previous, transaction):
            continue
        expected = _expected_balance(previous, transaction)
        actual = _decimal(getattr(transaction, "balance", None))
        if expected != actual:
            exceptions.extend(
                (
                    TransactionException("page_transition_continuity_failed", row_index, "balance"),
                    TransactionException("possible_missing_transaction_row", row_index, "balance"),
                )
            )


def _evaluate_duplicate_rows(transactions: list[Any], exceptions: list[TransactionException]) -> None:
    seen: set[tuple[Any, ...]] = set()
    for row_index, transaction in enumerate(transactions):
        fingerprint = _duplicate_fingerprint(transaction)
        if fingerprint is None:
            continue
        if fingerprint in seen:
            exceptions.append(TransactionException("duplicate_transaction", row_index))
        else:
            seen.add(fingerprint)


def _is_proven_reconciliation_pair(previous: Any, transaction: Any) -> bool:
    direction = _direction(transaction)
    return (
        direction is not None
        and _decimal(getattr(previous, "balance", None)) is not None
        and _decimal(getattr(transaction, "balance", None)) is not None
        and _has_ocr_evidence(previous, "balance")
        and all(_has_ocr_evidence(transaction, field) for field in ("date", direction, "balance"))
    )


def _is_proven_opening_transaction(transaction: Any) -> bool:
    direction = _direction(transaction)
    return (
        direction is not None
        and _decimal(getattr(transaction, "balance", None)) is not None
        and all(_has_ocr_evidence(transaction, field) for field in ("date", direction, "balance"))
    )


def _expected_balance(previous: Any, transaction: Any) -> Decimal:
    previous_balance = _decimal(getattr(previous, "balance", None)) or Decimal("0")
    return _expected_balance_from(previous_balance, transaction)


def _expected_balance_from(previous_balance: Decimal, transaction: Any) -> Decimal:
    direction = _direction(transaction)
    if direction is None:
        raise ValueError("a reconciliation transaction must have exactly one direction")
    amount = _decimal(getattr(transaction, direction, None)) or Decimal("0")
    return previous_balance - amount if direction == "debit" else previous_balance + amount


def _direction(transaction: Any) -> str | None:
    debit = _decimal(getattr(transaction, "debit", None))
    credit = _decimal(getattr(transaction, "credit", None))
    if (debit is None) == (credit is None):
        return None
    return "debit" if debit is not None else "credit"


def _duplicate_fingerprint(transaction: Any) -> tuple[Any, ...] | None:
    direction = _direction(transaction)
    if direction is None or getattr(transaction, "page_number", None) is None:
        return None
    fields = ("date", direction, "balance")
    if not all(_has_ocr_evidence(transaction, field) and _has_ocr_bbox(transaction, field) for field in fields):
        return None
    provenance = getattr(transaction, "field_provenance", {})
    return (
        getattr(transaction, "page_number"),
        getattr(transaction, "date", None),
        getattr(transaction, "time", None),
        getattr(transaction, "description", None),
        _decimal(getattr(transaction, "debit", None)),
        _decimal(getattr(transaction, "credit", None)),
        _decimal(getattr(transaction, "balance", None)),
        tuple(_bbox_key(provenance[field]["bbox"]) for field in fields),
    )


def _has_ocr_evidence(transaction: Any, field: str) -> bool:
    provenance = getattr(transaction, "field_provenance", {})
    value = provenance.get(field) if isinstance(provenance, Mapping) else None
    return isinstance(value, Mapping) and value.get("source") == "ocr" and bool(value.get("evidence"))


def _has_ocr_bbox(transaction: Any, field: str) -> bool:
    provenance = getattr(transaction, "field_provenance", {})
    value = provenance.get(field) if isinstance(provenance, Mapping) else None
    return isinstance(value, Mapping) and isinstance(value.get("bbox"), Mapping)


def _bbox_key(bbox: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((str(key), repr(value)) for key, value in bbox.items()))
