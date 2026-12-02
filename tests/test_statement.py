from app.statement import extract_bank_statement
from app.schemas import BoundingBox, PageResult, Point, TextBlock


def _page(number: int, text: str) -> PageResult:
    block = TextBlock(
        text=text,
        confidence=0.99,
        bounding_box=BoundingBox(points=[Point(x=0, y=0), Point(x=1, y=0), Point(x=1, y=1), Point(x=0, y=1)]),
    )
    return PageResult(page_number=number, extracted_text=text, text_blocks=[block], bounding_boxes=[block.bounding_box], confidence=0.99)


def test_extracts_statement_header_and_transaction_amounts():
    page = _page(
        1,
        """เลขที่บัญชีเงินฝาก
006-2-49167-1
รอบระหว่างวันที่
01/02/2025 - 30/06/2025
13-02-25
17:35
ฝากด้วยเช็อค
369,685.00
369,931.72
K PLUS SME
20-02-25
09:56
โอนเงิน
369,685.00
246.72
K PLUS SME""",
    )

    document = extract_bank_statement([page])

    assert document.data.account_number == "006-2-49167-1"
    assert document.data.period_start == "01/02/2025"
    assert document.data.period_end == "30/06/2025"
    assert len(document.data.transactions) == 2
    assert document.data.transactions[0].credit == 369685.0
    assert document.data.transactions[0].balance == 369931.72
    assert document.data.transactions[1].debit == 369685.0
    assert document.data.transactions[1].balance == 246.72


def test_classifies_received_transfer_as_credit_not_debit():
    page = _page(
        1,
        """27-02-25
02:21
รับโอนเงินอัตโนมัติ
847,800.04
848,046.76
โอนเข้า/หักบัญชีอัตโนมัติ""",
    )

    transaction = extract_bank_statement([page]).data.transactions[0]

    assert transaction.credit == 847800.04
    assert transaction.debit is None
