from app.config import Settings


def test_statement_ocr_field_confidence_thresholds_are_configurable():
    settings = Settings(
        statement_ocr_date_confidence_threshold=0.91,
        statement_ocr_debit_confidence_threshold=0.81,
        statement_ocr_credit_confidence_threshold=0.82,
        statement_ocr_balance_confidence_threshold=0.93,
    )

    settings.validate()

    assert settings.statement_ocr_field_confidence_thresholds == {
        "date": 0.91,
        "debit": 0.81,
        "credit": 0.82,
        "balance": 0.93,
    }