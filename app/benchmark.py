"""Metrics for benchmark runs against the bank-statement response pipeline."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import floor
from typing import Any


_TRANSACTION_FIELDS = (
    "date",
    "time",
    "description",
    "debit",
    "credit",
    "balance",
    "channel",
    "teller_no",
)
_HEADER_FIELDS = ("account_number", "period_start", "period_end", "opening_balance", "closing_balance")


@dataclass(frozen=True)
class BenchmarkSample:
    """One completed request to the existing statement response pipeline."""

    name: str
    response: Mapping[str, Any]
    latency_seconds: float


def build_statement_benchmark_report(
    samples: Iterable[BenchmarkSample],
    *,
    ground_truth: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build an aggregate report without inventing accuracy when truth is absent."""
    sample_reports: list[dict[str, Any]] = []
    processing_times: list[float] = []
    latencies: list[float] = []
    total_counts = _empty_counts()
    predictions: dict[str, Mapping[str, Any]] = {}

    for sample in samples:
        data = _statement_data(sample.response)
        processing_time = _number(sample.response.get("processing_time"), "processing_time")
        latency = _number(sample.latency_seconds, "latency_seconds")
        counts = _statement_counts(data)
        sample_reports.append(
            {
                "name": sample.name,
                "processing_time_seconds": processing_time,
                "latency_seconds": latency,
                "counts": counts,
            }
        )
        processing_times.append(processing_time)
        latencies.append(latency)
        predictions[sample.name] = data
        for key, value in counts.items():
            total_counts[key] += value

    report: dict[str, Any] = {
        "sample_count": len(sample_reports),
        "samples": sample_reports,
        "processing_time_seconds": _summary(processing_times),
        "latency_seconds": _summary(latencies),
        "counts": total_counts,
    }
    if ground_truth is not None:
        report["ground_truth"] = _ground_truth_metrics(predictions, ground_truth)
    return report


def _statement_data(response: Mapping[str, Any]) -> Mapping[str, Any]:
    structured_data = response.get("structured_data")
    if not isinstance(structured_data, Mapping) or not isinstance(structured_data.get("data"), Mapping):
        raise ValueError("statement response must contain structured_data.data")
    data = structured_data["data"]
    if not isinstance(data.get("transactions", []), list):
        raise ValueError("statement response data.transactions must be a list")
    return data


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{name} must be a non-negative number")
    return float(value)


def _empty_counts() -> dict[str, int]:
    return {
        "transactions": 0,
        "reconciliation_exceptions": 0,
        "review_required": 0,
        "vlm_exception_rows": 0,
        "vlm_exceptions": 0,
    }


def _statement_counts(data: Mapping[str, Any]) -> dict[str, int]:
    counts = _empty_counts()
    transactions = data.get("transactions", [])
    counts["transactions"] = len(transactions)
    for transaction in transactions:
        if not isinstance(transaction, Mapping):
            raise ValueError("statement response data.transactions must contain objects")
        exception_codes = transaction.get("exception_codes", [])
        if not isinstance(exception_codes, list) or not all(isinstance(code, str) for code in exception_codes):
            raise ValueError("transaction exception_codes must be a list of strings")
        counts["reconciliation_exceptions"] += sum("reconciliation" in code for code in exception_codes)
        counts["review_required"] += int(transaction.get("review_required") is True)
        vlm_codes = [code for code in exception_codes if code.startswith("vlm_")]
        counts["vlm_exception_rows"] += int(bool(vlm_codes))
        counts["vlm_exceptions"] += len(vlm_codes)
    return counts


def _summary(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "mean": None, "p50": None, "p95": None, "p99": None}
    return {
        "count": len(values),
        "mean": round(sum(values) / len(values), 6),
        "p50": _percentile(values, 0.50),
        "p95": _percentile(values, 0.95),
        "p99": _percentile(values, 0.99),
    }


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    index = (len(ordered) - 1) * percentile
    lower = floor(index)
    upper = min(lower + 1, len(ordered) - 1)
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower), 6)


def _ground_truth_metrics(
    predictions: Mapping[str, Mapping[str, Any]], ground_truth: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    field_evaluated = field_matched = 0
    expected_rows = predicted_rows = matched_rows = 0
    for name, expected in ground_truth.items():
        if not isinstance(expected, Mapping):
            raise ValueError(f"ground truth for {name} must be an object")
        predicted = predictions.get(name)
        if predicted is None:
            continue
        for field in _HEADER_FIELDS:
            if field in expected:
                field_evaluated += 1
                field_matched += int(predicted.get(field) == expected[field])
        expected_transactions = _transactions(expected, f"ground truth for {name}")
        predicted_transactions = _transactions(predicted, f"response for {name}")
        expected_rows += len(expected_transactions)
        predicted_rows += len(predicted_transactions)
        for index, expected_row in enumerate(expected_transactions):
            predicted_row = predicted_transactions[index] if index < len(predicted_transactions) else {}
            comparable_fields = [field for field in _TRANSACTION_FIELDS if field in expected_row]
            field_evaluated += len(comparable_fields)
            field_matched += sum(predicted_row.get(field) == expected_row[field] for field in comparable_fields)
            if comparable_fields and all(predicted_row.get(field) == expected_row[field] for field in comparable_fields):
                matched_rows += 1
    precision = matched_rows / predicted_rows if predicted_rows else None
    recall = matched_rows / expected_rows if expected_rows else None
    f1 = 2 * precision * recall / (precision + recall) if precision is not None and recall is not None and precision + recall else None
    return {
        "samples": len(ground_truth),
        "field_metrics": {
            "evaluated": field_evaluated,
            "matched": field_matched,
            "accuracy": field_matched / field_evaluated if field_evaluated else None,
        },
        "row_metrics": {
            "expected": expected_rows,
            "predicted": predicted_rows,
            "matched": matched_rows,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        },
    }


def _transactions(data: Mapping[str, Any], context: str) -> list[Mapping[str, Any]]:
    transactions = data.get("transactions", [])
    if not isinstance(transactions, list) or not all(isinstance(row, Mapping) for row in transactions):
        raise ValueError(f"{context} transactions must be a list of objects")
    return transactions
