"""Pure, field-aware transaction exception evaluation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence


BLOCKING_EXCEPTION_CODES = frozenset(
    {
        "missing_date",
        "missing_balance",
        "invalid_date_format",
        "ambiguous_direction",
        "missing_direction",
        "opening_balance_unverifiable",
        "balance_reconciliation_failed",
        "ocr_evidence_missing",
        "low_ocr_confidence",
        "layout_missing_amount",
        "layout_missing_balance",
        "layout_column_boundary_ambiguous",
        "layout_row_bounds_overlap",
        "vlm_timeout",
        "vlm_invalid_json",
        "vlm_unreadable_output",
        "vlm_invalid_response",
        "vlm_request_failed",
    }
)


@dataclass(frozen=True)
class TransactionException:
    code: str
    row_index: int
    field: str | None = None


@dataclass(frozen=True)
class TransactionEvaluation:
    exceptions: list[TransactionException]
    review_required: bool


def evaluate_transaction_exceptions(
    rows: Sequence[Mapping[str, Any]],
    *,
    opening_balance: Decimal | int | float | str | None = None,
    blocking_codes: frozenset[str] = BLOCKING_EXCEPTION_CODES,
    ocr_confidence_thresholds: Mapping[str, float] | None = None,
) -> TransactionEvaluation:
    exceptions: list[TransactionException] = []
    previous_balance = _decimal(opening_balance)

    for row_index, row in enumerate(rows):
        layout_codes = row.get("layout_exception_codes", ())
        if isinstance(layout_codes, Sequence) and not isinstance(layout_codes, (str, bytes)):
            for code in layout_codes:
                if isinstance(code, str):
                    exceptions.append(TransactionException(code, row_index, "layout"))
        row_opening_balance = _decimal(row.get("opening_balance")) if row_index == 0 else None
        reconciliation_balance = row_opening_balance if row_opening_balance is not None else previous_balance
        if row_index == 0 and reconciliation_balance is None:
            exceptions.append(TransactionException("opening_balance_unverifiable", row_index, "opening_balance"))
        _evaluate_row(row, row_index, exceptions, reconciliation_balance, ocr_confidence_thresholds)
        balance = _decimal(row.get("balance"))
        if balance is not None:
            previous_balance = balance

    return TransactionEvaluation(
        exceptions=exceptions,
        review_required=any(exception.code in blocking_codes for exception in exceptions),
    )


def _evaluate_row(
    row: Mapping[str, Any],
    row_index: int,
    exceptions: list[TransactionException],
    previous_balance: Decimal | None,
    ocr_confidence_thresholds: Mapping[str, float] | None,
) -> None:
    date = row.get("date")
    balance = _decimal(row.get("balance"))
    debit = _decimal(row.get("debit"))
    credit = _decimal(row.get("credit"))

    if not date:
        exceptions.append(TransactionException("missing_date", row_index, "date"))
    elif not _valid_date(date):
        exceptions.append(TransactionException("invalid_date_format", row_index, "date"))
    if balance is None:
        exceptions.append(TransactionException("missing_balance", row_index, "balance"))
    if debit is not None and credit is not None:
        exceptions.append(TransactionException("ambiguous_direction", row_index, "direction"))
    elif debit is None and credit is None:
        exceptions.append(TransactionException("missing_direction", row_index, "direction"))

    for field in ("date", "balance", "debit" if debit is not None else "credit"):
        if row.get(field) is not None and not _has_ocr_evidence(row, field):
            exceptions.append(TransactionException("ocr_evidence_missing", row_index, field))
        elif _has_low_ocr_confidence(row, field, ocr_confidence_thresholds):
            exceptions.append(TransactionException("low_ocr_confidence", row_index, field))

    if (
        previous_balance is not None
        and balance is not None
        and (debit is None) != (credit is None)
        and _has_ocr_evidence(row, "balance")
    ):
        expected = previous_balance - (debit or Decimal("0")) + (credit or Decimal("0"))
        if expected != balance:
            exceptions.append(TransactionException("balance_reconciliation_failed", row_index, "balance"))


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return Decimal(str(value).replace(",", "")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _valid_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return any(_parses_date(value, fmt) for fmt in ("%d-%m-%y", "%d-%m-%Y", "%d/%m/%y", "%d/%m/%Y", "%d/%m", "%Y-%m-%d"))


def _parses_date(value: str, fmt: str) -> bool:
    try:
        datetime.strptime(f"{value}/2001", "%d/%m/%Y") if fmt == "%d/%m" else datetime.strptime(value, fmt)
    except ValueError:
        return False
    return True


def _has_ocr_evidence(row: Mapping[str, Any], field: str) -> bool:
    provenance = row.get("provenance")
    if not isinstance(provenance, Mapping):
        return False
    field_provenance = provenance.get(field)
    return (
        isinstance(field_provenance, Mapping)
        and field_provenance.get("source") == "ocr"
        and bool(field_provenance.get("evidence"))
    )


def _has_low_ocr_confidence(
    row: Mapping[str, Any],
    field: str,
    ocr_confidence_thresholds: Mapping[str, float] | None,
) -> bool:
    if ocr_confidence_thresholds is None:
        return False
    threshold = ocr_confidence_thresholds.get(field)
    provenance = row.get("provenance")
    if threshold is None or not isinstance(provenance, Mapping):
        return False
    field_provenance = provenance.get(field)
    if not isinstance(field_provenance, Mapping) or field_provenance.get("source") != "ocr":
        return False
    confidence = field_provenance.get("confidence")
    return (
        isinstance(confidence, (int, float))
        and not isinstance(confidence, bool)
        and confidence < threshold
    )
