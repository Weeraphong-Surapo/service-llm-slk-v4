from app.vlm import accept_transaction_row


def test_accepts_reconciled_transaction_with_valid_date_and_json():
    assert accept_transaction_row(
        date="13-02-25",
        previous_balance=246.72,
        debit=None,
        credit=369685.00,
        balance=369931.72,
        vlm_json_valid=True,
    )


def test_rejects_transaction_when_balance_does_not_reconcile():
    assert not accept_transaction_row(
        date="13-02-25",
        previous_balance=246.72,
        debit=None,
        credit=369685.00,
        balance=369900.00,
        vlm_json_valid=True,
    )
