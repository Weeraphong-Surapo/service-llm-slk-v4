from app.transaction_exceptions import evaluate_transaction_exceptions


def test_first_row_without_explicit_opening_balance_requires_review():
    result = evaluate_transaction_exceptions(
        [
            {
                "date": "01-01-25",
                "debit": "10.00",
                "balance": "90.00",
                "provenance": {
                    "date": {"source": "ocr", "evidence": "01-01-25"},
                    "debit": {"source": "ocr", "evidence": "10.00"},
                    "balance": {"source": "ocr", "evidence": "90.00"},
                },
            }
        ]
    )

    assert [exception.code for exception in result.exceptions] == ["opening_balance_unverifiable"]
    assert result.review_required is True


def test_first_row_uses_its_explicit_opening_balance_for_minor_unit_reconciliation():
    result = evaluate_transaction_exceptions(
        [
            {
                "opening_balance": "0.10",
                "date": "01-01-25",
                "credit": "0.20",
                "balance": "0.30",
                "provenance": {
                    "date": {"source": "ocr", "evidence": "01-01-25"},
                    "credit": {"source": "ocr", "evidence": "0.20"},
                    "balance": {"source": "ocr", "evidence": "0.30"},
                },
            }
        ]
    )

    assert result.exceptions == []
    assert result.review_required is False


def test_ocr_provenance_requires_field_evidence():
    result = evaluate_transaction_exceptions(
        [
            {
                "date": "01-01-25",
                "debit": "10.00",
                "balance": "90.00",
                "provenance": {
                    "date": {"source": "ocr"},
                    "debit": {"source": "ocr", "evidence": "10.00"},
                    "balance": {"source": "ocr", "evidence": "90.00"},
                },
            }
        ],
        opening_balance="100.00",
    )

    assert [(exception.code, exception.field) for exception in result.exceptions] == [
        ("ocr_evidence_missing", "date")
    ]


def test_reports_each_field_validation_code():
    evidence = {"source": "ocr", "evidence": "visible"}
    result = evaluate_transaction_exceptions(
        [
            {"debit": "10.00", "balance": "90.00", "provenance": {"debit": evidence, "balance": evidence}},
            {
                "date": "2025/01/01",
                "debit": "0.01",
                "balance": "89.99",
                "provenance": {"date": evidence, "debit": evidence, "balance": evidence},
            },
            {
                "date": "02-01-25",
                "debit": "1.00",
                "credit": "1.00",
                "balance": "89.99",
                "provenance": {"date": evidence, "debit": evidence, "credit": evidence, "balance": evidence},
            },
            {
                "date": "03-01-25",
                "balance": "89.99",
                "provenance": {"date": evidence, "balance": evidence},
            },
            {
                "date": "04-01-25",
                "debit": "1.00",
                "provenance": {"date": evidence, "debit": evidence},
            },
        ],
        opening_balance="100.00",
    )

    assert {exception.code for exception in result.exceptions} == {
        "missing_date",
        "invalid_date_format",
        "ambiguous_direction",
        "missing_direction",
        "missing_balance",
    }


def test_reconciliation_uses_decimal_minor_units_and_the_configured_blocking_set():
    evidence = {"source": "ocr", "evidence": "visible"}
    result = evaluate_transaction_exceptions(
        [
            {
                "date": "01-01-25",
                "credit": "0.20",
                "balance": "0.31",
                "provenance": {"date": evidence, "credit": evidence, "balance": evidence},
            }
        ],
        opening_balance="0.10",
        blocking_codes=frozenset({"missing_date"}),
    )

    assert [(exception.code, exception.field) for exception in result.exceptions] == [
        ("balance_reconciliation_failed", "balance")
    ]
    assert result.review_required is False


def test_low_ocr_confidence_uses_each_field_threshold_and_requires_ocr_provenance():
    result = evaluate_transaction_exceptions(
        [
            {
                "date": "01-01-25",
                "debit": "10.00",
                "balance": "90.00",
                "provenance": {
                    "date": {"source": "ocr", "evidence": "01-01-25", "confidence": 0.89},
                    "debit": {"source": "ocr", "evidence": "10.00", "confidence": 0.90},
                    "balance": {"source": "ocr", "evidence": "90.00", "confidence": 0.79},
                },
            }
        ],
        opening_balance="100.00",
        ocr_confidence_thresholds={"date": 0.90, "debit": 0.90, "credit": 0.90, "balance": 0.80},
    )

    assert [(exception.code, exception.field) for exception in result.exceptions] == [
        ("low_ocr_confidence", "date"),
        ("low_ocr_confidence", "balance"),
    ]
    assert result.review_required is True


def test_layout_exception_codes_ignores_a_malformed_string_value():
    evidence = {"source": "ocr", "evidence": "visible"}
    result = evaluate_transaction_exceptions(
        [
            {
                "opening_balance": "100.00",
                "date": "01-01-25",
                "debit": "10.00",
                "balance": "90.00",
                "layout_exception_codes": "layout_missing_balance",
                "provenance": {"date": evidence, "debit": evidence, "balance": evidence},
            }
        ]
    )

    assert result.exceptions == []
    assert result.review_required is False


def test_scb_short_slash_date_is_a_valid_transaction_date():
    evidence = {"source": "ocr", "evidence": "visible"}

    result = evaluate_transaction_exceptions(
        [
            {
                "date": "08/01/25",
                "debit": "100.00",
                "balance": "900.00",
                "provenance": {"date": evidence, "debit": evidence, "balance": evidence},
            }
        ],
        opening_balance="1000.00",
    )

    assert result.exceptions == []
    assert result.review_required is False


def test_low_ocr_confidence_ignores_missing_confidence_and_non_ocr_provenance():
    result = evaluate_transaction_exceptions(
        [
            {
                "date": "01-01-25",
                "debit": "10.00",
                "balance": "90.00",
                "provenance": {
                    "date": {"source": "ocr", "evidence": "01-01-25"},
                    "debit": {"source": "llm", "evidence": "10.00", "confidence": 0.01},
                    "balance": {"source": "ocr", "evidence": "90.00", "confidence": 0.95},
                },
            }
        ],
        opening_balance="100.00",
        ocr_confidence_thresholds={"date": 0.90, "debit": 0.90, "credit": 0.90, "balance": 0.90},
    )

    assert [(exception.code, exception.field) for exception in result.exceptions] == [
        ("ocr_evidence_missing", "debit"),
    ]
