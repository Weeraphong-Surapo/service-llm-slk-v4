from app.benchmark import BenchmarkSample, build_statement_benchmark_report


def _response(*, processing_time: float, transactions: list[dict]) -> dict:
    return {
        "processing_time": processing_time,
        "structured_data": {"data": {"account_number": "001", "transactions": transactions}},
    }


def test_benchmark_reports_pipeline_times_counts_and_percentiles_without_ground_truth():
    report = build_statement_benchmark_report(
        [
            BenchmarkSample(
                name="first.pdf",
                response=_response(
                    processing_time=0.2,
                    transactions=[
                        {"date": "01-01-25", "balance": 100.0, "review_required": True,
                         "exception_codes": ["opening_balance_reconciliation_failed", "vlm_timeout"]},
                        {"date": "02-01-25", "balance": 150.0, "review_required": False,
                         "exception_codes": []},
                    ],
                ),
                latency_seconds=0.3,
            ),
            BenchmarkSample(
                name="second.pdf",
                response=_response(processing_time=0.4, transactions=[]),
                latency_seconds=0.5,
            ),
        ]
    )

    assert report["sample_count"] == 2
    assert report["processing_time_seconds"] == {"count": 2, "mean": 0.3, "p50": 0.3, "p95": 0.39, "p99": 0.398}
    assert report["latency_seconds"] == {"count": 2, "mean": 0.4, "p50": 0.4, "p95": 0.49, "p99": 0.498}
    assert report["counts"] == {
        "transactions": 2,
        "reconciliation_exceptions": 1,
        "review_required": 1,
        "vlm_exception_rows": 1,
        "vlm_exceptions": 1,
    }
    assert "ground_truth" not in report


def test_benchmark_calculates_field_and_row_metrics_only_when_ground_truth_is_supplied():
    report = build_statement_benchmark_report(
        [
            BenchmarkSample(
                name="statement.pdf",
                response=_response(
                    processing_time=0.2,
                    transactions=[
                        {"date": "01-01-25", "description": "rent", "debit": 100.0, "balance": 900.0},
                        {"date": "02-01-25", "description": "deposit", "credit": 50.0, "balance": 950.0},
                    ],
                ),
                latency_seconds=0.25,
            )
        ],
        ground_truth={
            "statement.pdf": {
                "account_number": "001",
                "transactions": [
                    {"date": "01-01-25", "description": "rent", "debit": 100.0, "balance": 900.0},
                    {"date": "02-01-25", "description": "deposit", "credit": 60.0, "balance": 960.0},
                ],
            }
        },
    )

    assert report["ground_truth"] == {
        "samples": 1,
        "field_metrics": {"evaluated": 9, "matched": 7, "accuracy": 7 / 9},
        "row_metrics": {"expected": 2, "predicted": 2, "matched": 1, "precision": 0.5, "recall": 0.5, "f1": 0.5},
    }


def test_benchmark_rejects_missing_or_malformed_statement_data():
    sample = BenchmarkSample(name="bad.pdf", response={"processing_time": 0.1}, latency_seconds=0.2)

    try:
        build_statement_benchmark_report([sample])
    except ValueError as error:
        assert "structured_data.data" in str(error)
    else:
        raise AssertionError("expected malformed pipeline response to be rejected")
