from __future__ import annotations

import re
import time
from io import BytesIO
from typing import TYPE_CHECKING, Any, Mapping, Protocol

from PIL import Image
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from app.schemas import PageResult, TextBlock
from app.statement_accounting import ACCOUNTING_BLOCKING_EXCEPTION_CODES, evaluate_statement_accounting
from app.transaction_exceptions import BLOCKING_EXCEPTION_CODES, evaluate_transaction_exceptions
from app.vlm import VLMExtractionError, VLMTransactionResponse, accept_transaction_row, crop_transaction_row

if TYPE_CHECKING:
    from app.observability import StatementJobObservability

_AMOUNT = r"[0-9][0-9,]*\.\d{2}"
_DATE = r"\d{2}[-/]\d{2}[-/]\d{2}"


class BankTransaction(BaseModel):
    page_number: int | None = None
    date: str
    time: str | None = None
    description: str | None = None
    debit: float | None = None
    credit: float | None = None
    balance: float | None = None
    channel: str | None = None
    teller_no: str | None = None
    cheque_no: str | None = None
    review_required: bool = False
    exception_codes: list[str] = Field(default_factory=list)
    vlm_exception_codes: list[str] = Field(default_factory=list, exclude=True)
    layout_exception_codes: list[str] = Field(default_factory=list)
    field_provenance: dict[str, dict[str, Any]] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list)


class BankMetadata(BaseModel):
    code: str | None = None
    name: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    source: str | None = None
    evidence: str | None = None
    bounding_box: Any | None = None
    review_required: bool = True


class BankStatementData(BaseModel):
    bank: BankMetadata = Field(default_factory=BankMetadata)
    account_number: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    opening_balance: float | None = None
    closing_balance: float | None = None
    field_provenance: dict[str, dict[str, Any]] = Field(default_factory=dict)
    transactions: list[BankTransaction] = Field(default_factory=list)


@dataclass
class StatementDocument:
    data: BankStatementData
    warnings: list[str]


@dataclass(frozen=True)
class TransactionRowCrop:
    page_number: int
    y_start: float
    y_end: float


@dataclass(frozen=True)
class StatementLayoutProfile:
    """Coordinate rules for a bank-specific statement layout."""

    bank_code: str
    date_x: tuple[float, float]
    date_pattern: str
    opening_balance_label: str


SCB_LAYOUT_PROFILE = StatementLayoutProfile(
    bank_code="SCB",
    date_x=(0, 80),
    date_pattern=r"\d{2}/\d{2}/\d{2}",
    opening_balance_label="ยอดเงินคงเหลือยกมา",
)

BBL_LAYOUT_PROFILE = StatementLayoutProfile(
    bank_code="BBL",
    date_x=(170, 250),
    date_pattern=r"\d{2}/\d{2}",
    opening_balance_label="B/F",
)

KTB_LAYOUT_PROFILE = StatementLayoutProfile(
    bank_code="KTB",
    date_x=(0, 100),
    date_pattern=r"\d{2}/\d{2}/\d{4}",
    opening_balance_label="ยอดยกมา",
)


def _layout_profile(bank: BankMetadata) -> StatementLayoutProfile | None:
    """Select an explicit coordinate profile only for its identified bank."""
    return next(
        (profile for profile in (SCB_LAYOUT_PROFILE, BBL_LAYOUT_PROFILE, KTB_LAYOUT_PROFILE) if bank.code == profile.bank_code),
        None,
    )


def _amount(value: str) -> float:
    return float(value.replace(",", ""))


def _field_provenance(block: TextBlock) -> dict[str, Any]:
    return {
        "source": "ocr",
        "confidence": block.confidence,
        "evidence": block.text,
        "bbox": block.bounding_box.model_dump(),
    }


_BANK_ALIASES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("KBANK", "Kasikornbank", ("kbank", "kasikornbank", "ธนาคารกสิกรไทย")),
    ("SCB", "Siam Commercial Bank", ("scb", "siam commercial bank", "ธนาคารไทยพาณิชย์")),
    ("BBL", "Bangkok Bank", ("bbl", "bangkok bank", "ธนาคารกรุงเทพ")),
    ("KTB", "Krungthai Bank", ("ktb", "krungthai", "krungthai bank", "กรงไทย", "ธนาคารกรุงไทย")),
    ("BAY", "Bank of Ayudhya", ("bay", "bank of ayudhya", "krungsri", "ธนาคารกรุงศรีอยุธยา")),
)


def _normalise_bank_text(text: str) -> str:
    return re.sub(r"[^a-z0-9ก-๙]", "", text.casefold())


def _matches_bank_alias(text: str, alias: str) -> bool:
    if alias in {"kbank", "scb", "bbl", "ktb", "bay"}:
        return re.search(rf"(?<![a-z0-9]){alias}(?![a-z0-9])", text.casefold()) is not None
    return _normalise_bank_text(alias) in _normalise_bank_text(text)


def detect_bank_header(pages: list[PageResult]) -> BankMetadata:
    """Identify a bank only from a matching OCR block in the first-page header."""
    if not pages:
        return BankMetadata()
    first_page = pages[0]
    transaction_ys = [
        min(point.y for point in block.bounding_box.points)
        for block in first_page.text_blocks
        if min(point.x for point in block.bounding_box.points) < 260
        and re.fullmatch(_DATE, block.text.strip())
    ]
    header_bottom = min(transaction_ys) if transaction_ys else float("inf")
    for block in first_page.text_blocks:
        if min(point.y for point in block.bounding_box.points) >= header_bottom:
            continue
        for code, name, aliases in _BANK_ALIASES:
            if any(_matches_bank_alias(block.text, alias) for alias in aliases):
                return BankMetadata(
                    code=code,
                    name=name,
                    confidence=block.confidence,
                    source="ocr",
                    evidence=block.text,
                    bounding_box=block.bounding_box,
                    review_required=False,
                )
    return BankMetadata()


def _apply_transaction_evaluation(
    statement: BankStatementData, *, ocr_confidence_thresholds: Mapping[str, float] | None = None
) -> bool:
    transactions = statement.transactions
    evaluation = evaluate_transaction_exceptions(
        [
            {
                "date": transaction.date,
                "debit": transaction.debit,
                "credit": transaction.credit,
                "balance": transaction.balance,
                "provenance": transaction.field_provenance,
                "layout_exception_codes": transaction.layout_exception_codes,
            }
            for transaction in transactions
        ],
        opening_balance=statement.opening_balance,
        ocr_confidence_thresholds=ocr_confidence_thresholds,
    )
    accounting_evaluation = evaluate_statement_accounting(statement)
    exceptions = [*evaluation.exceptions, *accounting_evaluation.exceptions]
    exceptions_by_row: dict[int, list[str]] = {index: [] for index in range(len(transactions))}
    for exception in exceptions:
        exceptions_by_row[exception.row_index].append(exception.code)
    for index, transaction in enumerate(transactions):
        transaction.exception_codes = list(dict.fromkeys([
            *transaction.vlm_exception_codes,
            *exceptions_by_row[index],
        ]))
        transaction.review_required = any(
            code in BLOCKING_EXCEPTION_CODES | ACCOUNTING_BLOCKING_EXCEPTION_CODES
            for code in transaction.exception_codes
        )
    return any(transaction.review_required for transaction in transactions)


def transaction_row_crops(page: PageResult) -> list[TransactionRowCrop]:
    starts = sorted(
        min(point.y for point in block.bounding_box.points)
        for block in page.text_blocks
        if min(point.x for point in block.bounding_box.points) < 260 and re.fullmatch(_DATE, block.text.strip())
    )
    return [
        TransactionRowCrop(page.page_number, y, starts[index + 1])
        for index, y in enumerate(starts[:-1])
    ] + ([TransactionRowCrop(page.page_number, starts[-1], float("inf"))] if starts else [])


def _header_value(lines: list[str], label: str) -> str | None:
    for index, line in enumerate(lines):
        if label in line:
            for candidate in lines[index + 1 : index + 4]:
                if candidate.strip():
                    return candidate.strip()
    return None


def _summary_balance(
    rows: list[tuple[TextBlock, float, float]], label: str
) -> tuple[float, dict[str, Any]] | None:
    """Return a balance only when one OCR amount shares a matching summary row."""
    for label_block, label_x, label_y in rows:
        if not label_block.text.strip().startswith(label):
            continue
        candidates = [
            block
            for block, x, y in rows
            if x > label_x and abs(y - label_y) < 30 and re.fullmatch(_AMOUNT, block.text.strip())
        ]
        if len(candidates) == 1:
            value_block = candidates[0]
            return _amount(value_block.text.strip()), _field_provenance(value_block)
    return None


def _row_cells(
    rows: list[tuple[TextBlock, float, float]], start_y: float, end_y: float, profile: StatementLayoutProfile
) -> list[tuple[TextBlock, float, float]]:
    """Limit a row to the profile's table area before assigning coordinate columns."""
    return [row for row in rows if profile.date_x[0] <= row[1] and start_y <= row[2] < end_y]


def _extract_scb_layout(
    page: PageResult,
    rows: list[tuple[TextBlock, float, float]],
    bank: BankMetadata,
    *,
    evaluate: bool,
    ocr_confidence_thresholds: Mapping[str, float] | None,
) -> StatementDocument:
    """Extract the SCB coordinate layout without applying KBank column rules."""
    profile = SCB_LAYOUT_PROFILE
    opening_summary = _summary_balance(rows, SCB_LAYOUT_PROFILE.opening_balance_label)
    starts = [
        (block, y, max(point.y for point in block.bounding_box.points))
        for block, x, y in rows
        if SCB_LAYOUT_PROFILE.date_x[0] <= x < SCB_LAYOUT_PROFILE.date_x[1]
        and re.fullmatch(SCB_LAYOUT_PROFILE.date_pattern, block.text.strip())
    ]
    transactions: list[BankTransaction] = []
    for index, (date_block, y, date_bottom) in enumerate(starts):
        next_start_y = starts[index + 1][1] if index + 1 < len(starts) else None
        start_y = y - 8 if index == 0 else (starts[index - 1][1] + y) / 2
        end_y = (y + next_start_y) / 2 if next_start_y is not None else float("inf")
        cells = _row_cells(rows, start_y, end_y, profile)
        layout_codes: list[str] = []
        if next_start_y is not None and next_start_y < date_bottom:
            layout_codes.append("layout_row_bounds_overlap")
        if index and y < starts[index - 1][2]:
            layout_codes.append("layout_row_bounds_overlap")

        def first_in_column(left: float, right: float, pattern: str | None = None) -> TextBlock | None:
            return next(
                (
                    block
                    for block, x, _ in cells
                    if left <= x < right and (pattern is None or re.fullmatch(pattern, block.text.strip()))
                ),
                None,
            )

        time_block = first_in_column(80, 170, r"\d{2}:\d{2}")
        code_block = first_in_column(170, 240)
        channel_block = first_in_column(240, 340)
        cheque_block = first_in_column(340, 430)
        debit_block = first_in_column(530, 665, _AMOUNT)
        credit_block = first_in_column(665, 800, _AMOUNT)
        balance_block = next(
            (block for block, x, _ in cells if 900 <= x < 1100 and re.search(_AMOUNT, block.text)),
            None,
        )
        description_block = first_in_column(1150, float("inf"))
        if debit_block is None and credit_block is None:
            layout_codes.append("layout_missing_amount")
        if balance_block is None:
            layout_codes.append("layout_missing_balance")

        def value(block: TextBlock | None) -> float | None:
            match = re.search(_AMOUNT, block.text) if block is not None else None
            return _amount(match.group(0)) if match is not None else None

        balance_match = re.search(_AMOUNT, balance_block.text) if balance_block is not None else None
        merged_description = (
            balance_block.text[balance_match.end() :].strip()
            if balance_match is not None and balance_block is not None
            else None
        )
        description = description_block.text.strip() if description_block else (merged_description or None)

        field_blocks = {
            "date": date_block,
            "time": time_block,
            "teller_no": code_block,
            "channel": channel_block,
            "cheque_no": cheque_block,
            "debit": debit_block,
            "credit": credit_block,
            "balance": balance_block,
            "description": description_block or (balance_block if merged_description else None),
        }
        transactions.append(
            BankTransaction(
                page_number=page.page_number,
                date=date_block.text.strip(),
                time=time_block.text.strip() if time_block else None,
                teller_no=code_block.text.strip() if code_block else None,
                channel=channel_block.text.strip() if channel_block else None,
                cheque_no=cheque_block.text.strip() if cheque_block else None,
                description=description,
                debit=value(debit_block),
                credit=value(credit_block),
                balance=value(balance_block),
                layout_exception_codes=list(dict.fromkeys(layout_codes)),
                field_provenance={name: _field_provenance(block) for name, block in field_blocks.items() if block is not None},
                evidence=[cell[0].text.strip() for cell in cells],
            )
        )
    document = StatementDocument(
        data=BankStatementData(
            bank=bank,
            opening_balance=opening_summary[0] if opening_summary else None,
            field_provenance={"opening_balance": opening_summary[1]} if opening_summary else {},
            transactions=transactions,
        ),
        warnings=[] if transactions else ["no_statement_transactions_extracted"],
    )
    if evaluate and _apply_transaction_evaluation(
        document.data, ocr_confidence_thresholds=ocr_confidence_thresholds
    ):
        document.warnings.append("transaction_review_required")
    return document


def _extract_bbl_layout(
    page: PageResult,
    rows: list[tuple[TextBlock, float, float]],
    bank: BankMetadata,
    *,
    evaluate: bool,
    ocr_confidence_thresholds: Mapping[str, float] | None,
) -> StatementDocument:
    """Extract Bangkok Bank's coordinate layout without applying other bank rules."""
    profile = BBL_LAYOUT_PROFILE
    account_block = next((block for block, x, _ in rows if 170 <= x < 600 and "Account" in block.text), None)
    account_match = re.search(r"Account\s*No\.?\s*([0-9-]+)", account_block.text, re.IGNORECASE) if account_block else None
    period_block = next(
        (block for block, x, _ in rows if 1100 <= x and re.search(r"\d{2}/\d{2}/\d{4}\s*-\s*\d{2}/\d{2}/\d{4}", block.text)),
        None,
    )
    period_match = re.search(r"(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})", period_block.text) if period_block else None
    opening_label = next(
        (block for block, x, _ in rows if BBL_LAYOUT_PROFILE.date_x[0] <= x < BBL_LAYOUT_PROFILE.date_x[1] and BBL_LAYOUT_PROFILE.opening_balance_label in block.text),
        None,
    )
    opening_y = min(point.y for point in opening_label.bounding_box.points) if opening_label else None
    opening_block = next(
        (
            block for block, x, y in rows
            if opening_y is not None and 1000 <= x < 1150 and abs(y - opening_y) < 30
            and re.fullmatch(_AMOUNT, block.text.strip())
        ),
        None,
    )
    starts = [
        (block, y, max(point.y for point in block.bounding_box.points))
        for block, x, y in rows
        if BBL_LAYOUT_PROFILE.date_x[0] <= x < BBL_LAYOUT_PROFILE.date_x[1]
        and re.fullmatch(BBL_LAYOUT_PROFILE.date_pattern, block.text.strip())
    ]
    transactions: list[BankTransaction] = []
    for index, (date_block, y, date_bottom) in enumerate(starts):
        next_start_y = starts[index + 1][1] if index + 1 < len(starts) else None
        start_y = y - 8 if index == 0 else (starts[index - 1][1] + y) / 2
        end_y = (y + next_start_y) / 2 if next_start_y is not None else float("inf")
        cells = _row_cells(rows, start_y, end_y, profile)
        layout_codes: list[str] = []
        if next_start_y is not None and next_start_y < date_bottom:
            layout_codes.append("layout_row_bounds_overlap")
        if index and y < starts[index - 1][2]:
            layout_codes.append("layout_row_bounds_overlap")

        def first_in_column(left: float, right: float, pattern: str | None = None) -> TextBlock | None:
            return next(
                (block for block, x, _ in cells if left <= x < right and (pattern is None or re.fullmatch(pattern, block.text.strip()))),
                None,
            )

        particulars_block = first_in_column(250, 470)
        cheque_block = first_in_column(470, 630)
        debit_block = first_in_column(630, 790, _AMOUNT)
        credit_block = first_in_column(790, 930, _AMOUNT)
        balance_block = first_in_column(1000, 1150, _AMOUNT)
        channel_block = first_in_column(1150, 1280)
        description_block = first_in_column(1280, float("inf"))
        if debit_block is None and credit_block is None:
            layout_codes.append("layout_missing_amount")
        if balance_block is None:
            layout_codes.append("layout_missing_balance")

        description_parts = [block.text.strip() for block in (particulars_block, description_block) if block is not None]
        description = " ".join(description_parts) or None
        description_provenance_block = description_block or particulars_block
        field_blocks = {
            "date": date_block,
            "description": description_provenance_block,
            "cheque_no": cheque_block,
            "debit": debit_block,
            "credit": credit_block,
            "balance": balance_block,
            "channel": channel_block,
        }
        transactions.append(
            BankTransaction(
                page_number=page.page_number,
                date=date_block.text.strip(),
                description=description,
                cheque_no=cheque_block.text.strip() if cheque_block else None,
                debit=_amount(debit_block.text.strip()) if debit_block else None,
                credit=_amount(credit_block.text.strip()) if credit_block else None,
                balance=_amount(balance_block.text.strip()) if balance_block else None,
                channel=channel_block.text.strip() if channel_block else None,
                layout_exception_codes=list(dict.fromkeys(layout_codes)),
                field_provenance={name: _field_provenance(block) for name, block in field_blocks.items() if block is not None},
                evidence=[cell[0].text.strip() for cell in sorted(cells, key=lambda cell: cell[1])],
            )
        )
    field_provenance = {
        name: _field_provenance(block)
        for name, block in (
            ("account_number", account_block if account_match else None),
            ("period_start", period_block if period_match else None),
            ("period_end", period_block if period_match else None),
            ("opening_balance", opening_block),
        )
        if block is not None
    }
    document = StatementDocument(
        data=BankStatementData(
            bank=bank,
            account_number=account_match.group(1) if account_match else None,
            period_start=period_match.group(1) if period_match else None,
            period_end=period_match.group(2) if period_match else None,
            opening_balance=_amount(opening_block.text.strip()) if opening_block else None,
            field_provenance=field_provenance,
            transactions=transactions,
        ),
        warnings=[] if transactions else ["no_statement_transactions_extracted"],
    )
    if evaluate and _apply_transaction_evaluation(document.data, ocr_confidence_thresholds=ocr_confidence_thresholds):
        document.warnings.append("transaction_review_required")
    return document


def _extract_ktb_layout(
    page: PageResult,
    rows: list[tuple[TextBlock, float, float]],
    bank: BankMetadata,
    *,
    evaluate: bool,
    ocr_confidence_thresholds: Mapping[str, float] | None,
) -> StatementDocument:
    """Extract Krungthai's coordinate columns without applying another bank's rules."""
    profile = KTB_LAYOUT_PROFILE
    account_block = next(
        (block for block, x, y in rows if x >= 1100 and y < 400 and re.fullmatch(r"\d{3}-\d-\d{5}-\d", block.text.strip())),
        None,
    )
    opening_label = next((block for block, _, _ in rows if profile.opening_balance_label in block.text), None)
    opening_y = min(point.y for point in opening_label.bounding_box.points) if opening_label else None
    opening_block = next(
        (
            block for block, x, y in rows
            if opening_y is not None and 1100 <= x < 1250 and abs(y - opening_y) < 30
            and re.fullmatch(_AMOUNT, block.text.strip())
        ),
        None,
    )
    starts = [
        (block, y, max(point.y for point in block.bounding_box.points))
        for block, x, y in rows
        if profile.date_x[0] <= x < profile.date_x[1] and re.fullmatch(profile.date_pattern, block.text.strip())
    ]
    transactions: list[BankTransaction] = []
    for index, (date_block, y, date_bottom) in enumerate(starts):
        next_start_y = starts[index + 1][1] if index + 1 < len(starts) else None
        start_y = y - 8 if index == 0 else (starts[index - 1][1] + y) / 2
        end_y = (y + next_start_y) / 2 if next_start_y is not None else float("inf")
        cells = _row_cells(rows, start_y, end_y, profile)
        layout_codes: list[str] = []
        if next_start_y is not None and next_start_y < date_bottom:
            layout_codes.append("layout_row_bounds_overlap")
        if index and y < starts[index - 1][2]:
            layout_codes.append("layout_row_bounds_overlap")

        def first_in_column(left: float, right: float, pattern: str | None = None) -> TextBlock | None:
            return next(
                (block for block, x, _ in cells if left <= x < right and (pattern is None or re.fullmatch(pattern, block.text.strip()))),
                None,
            )

        code_block = first_in_column(100, 220)
        description_block = first_in_column(220, 500)
        cheque_block = first_in_column(500, 680)
        amount_block = first_in_column(700, 900, _AMOUNT)
        balance_block = first_in_column(1100, 1250, _AMOUNT)
        branch_block = first_in_column(1250, 1350)
        operator_block = first_in_column(1350, float("inf"))
        if amount_block is None:
            layout_codes.append("layout_missing_amount")
        if balance_block is None:
            layout_codes.append("layout_missing_balance")
        code = code_block.text.strip() if code_block else ""
        description = description_block.text.strip() if description_block else None
        is_credit = code.endswith("DT") or (description is not None and " fr " in f" {description} ")
        direction = "credit" if is_credit else "debit"
        channel_block = operator_block or branch_block
        field_blocks = {
            "date": date_block,
            "teller_no": code_block,
            "description": description_block,
            "cheque_no": cheque_block,
            direction: amount_block,
            "balance": balance_block,
            "channel": channel_block,
        }
        transactions.append(
            BankTransaction(
                page_number=page.page_number,
                date=date_block.text.strip(),
                teller_no=code or None,
                description=description,
                cheque_no=cheque_block.text.strip() if cheque_block else None,
                debit=_amount(amount_block.text.strip()) if amount_block and not is_credit else None,
                credit=_amount(amount_block.text.strip()) if amount_block and is_credit else None,
                balance=_amount(balance_block.text.strip()) if balance_block else None,
                channel=channel_block.text.strip() if channel_block else None,
                layout_exception_codes=list(dict.fromkeys(layout_codes)),
                field_provenance={name: _field_provenance(block) for name, block in field_blocks.items() if block is not None},
                evidence=[cell[0].text.strip() for cell in sorted(cells, key=lambda cell: cell[1])],
            )
        )
    field_provenance = {
        name: _field_provenance(block)
        for name, block in (("account_number", account_block), ("opening_balance", opening_block))
        if block is not None
    }
    document = StatementDocument(
        data=BankStatementData(
            bank=bank,
            account_number=account_block.text.strip() if account_block else None,
            opening_balance=_amount(opening_block.text.strip()) if opening_block else None,
            field_provenance=field_provenance,
            transactions=transactions,
        ),
        warnings=[] if transactions else ["no_statement_transactions_extracted"],
    )
    if evaluate and _apply_transaction_evaluation(document.data, ocr_confidence_thresholds=ocr_confidence_thresholds):
        document.warnings.append("transaction_review_required")
    return document


def extract_bank_statement(pages: list[PageResult]) -> StatementDocument:
    lines = [line.strip() for page in pages for line in page.extracted_text.splitlines() if line.strip()]
    account_number = _header_value(lines, "เลขที่บัญชีเงินฝาก")
    period = _header_value(lines, "รอบระหว่างวันที่")
    period_match = re.search(r"(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})", period or "")
    transactions: list[BankTransaction] = []
    starts = [index for index, line in enumerate(lines) if re.fullmatch(_DATE, line)]
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        row = lines[start:end]
        if len(row) < 2:
            continue
        amounts = [_amount(value) for value in re.findall(_AMOUNT, " ".join(row))]
        if len(amounts) < 2:
            continue
        time = row[1] if re.fullmatch(r"\d{2}:\d{2}", row[1]) else None
        content = row[2 if time else 1 :]
        description = next((line for line in content if not re.fullmatch(_AMOUNT, line)), None)
        channel = next((line for line in content if line in {"K PLUS SME", "K BIZ"} or "Internet/Mobile" in line), None)
        amount, balance = amounts[-2:]
        is_debit = description is not None and not description.startswith("รับโอน") and (
            "โอนเงิน" in description or "ค่าธรรมเนียม" in description or "ภาษีหัก" in description
        )
        transactions.append(
            BankTransaction(
                date=row[0],
                time=time,
                description=description,
                debit=amount if is_debit else None,
                credit=None if is_debit else amount,
                balance=balance,
                channel=channel,
                evidence=row,
            )
        )
    warnings = []
    bank = detect_bank_header(pages)
    if not transactions:
        warnings.append("no_statement_transactions_extracted")
    return StatementDocument(
        data=BankStatementData(
            bank=bank,
            account_number=account_number,
            period_start=period_match.group(1) if period_match else None,
            period_end=period_match.group(2) if period_match else None,
            transactions=transactions,
        ),
        warnings=warnings,
    )


def extract_bank_statement_layout(
    pages: list[PageResult],
    *,
    evaluate: bool = True,
    ocr_confidence_thresholds: Mapping[str, float] | None = None,
) -> StatementDocument:
    """Extract KBank-style statement rows using OCR coordinates."""
    if len(pages) > 1:
        documents = [
            extract_bank_statement_layout(
                [page], evaluate=False, ocr_confidence_thresholds=ocr_confidence_thresholds
            )
            for page in pages
        ]
        first = next((document.data for document in documents if document.data.account_number or document.data.period_start), documents[0].data)
        opening_document = next((document.data for document in documents if document.data.opening_balance is not None), None)
        closing_document = next((document.data for document in reversed(documents) if document.data.closing_balance is not None), None)
        document = StatementDocument(
            data=BankStatementData(
                bank=detect_bank_header(pages),
                account_number=first.account_number,
                period_start=first.period_start,
                period_end=first.period_end,
                opening_balance=opening_document.opening_balance if opening_document else None,
                closing_balance=closing_document.closing_balance if closing_document else None,
                field_provenance={
                    **(opening_document.field_provenance if opening_document else {}),
                    **(closing_document.field_provenance if closing_document else {}),
                },
                transactions=[transaction for document in documents for transaction in document.data.transactions],
            ),
            warnings=list(dict.fromkeys(warning for document in documents for warning in document.warnings)),
        )
        if evaluate and _apply_transaction_evaluation(
            document.data, ocr_confidence_thresholds=ocr_confidence_thresholds
        ):
            document.warnings.append("transaction_review_required")
        return document
    rows = sorted(
        [
            (block, min(point.x for point in block.bounding_box.points), min(point.y for point in block.bounding_box.points))
            for page in pages for block in page.text_blocks if block.text.strip()
        ],
        key=lambda item: (item[2], item[1]),
    )
    bank = detect_bank_header(pages)
    if _layout_profile(bank) is SCB_LAYOUT_PROFILE:
        return _extract_scb_layout(
            pages[0],
            rows,
            bank,
            evaluate=evaluate,
            ocr_confidence_thresholds=ocr_confidence_thresholds,
        )
    if _layout_profile(bank) is BBL_LAYOUT_PROFILE:
        return _extract_bbl_layout(
            pages[0],
            rows,
            bank,
            evaluate=evaluate,
            ocr_confidence_thresholds=ocr_confidence_thresholds,
        )
    if _layout_profile(bank) is KTB_LAYOUT_PROFILE:
        return _extract_ktb_layout(
            pages[0],
            rows,
            bank,
            evaluate=evaluate,
            ocr_confidence_thresholds=ocr_confidence_thresholds,
        )
    def right_of(label: str) -> str | None:
        for block, x, y in rows:
            if label in block.text:
                candidates = sorted((r for r in rows if r[1] > x and abs(r[2] - y) < 30), key=lambda r: r[1])
                return candidates[-1][0].text.strip() if candidates else None
        return None
    account = right_of("เลขที่บัญชี")
    period = right_of("รอบระหว่าง") or ""
    period_match = re.search(r"(\d{2}/\d{2}/\d{4})\s*-?\s*(\d{2}/\d{2}/\d{4})", period)
    opening_summary = _summary_balance(rows, "ยอดยกมา")
    closing_summary = _summary_balance(rows, "ยอดยกไป")
    starts = [
        (block, x, y, max(point.y for point in block.bounding_box.points))
        for block, x, y in rows
        if x < 260 and re.fullmatch(_DATE, block.text.strip())
    ]
    transactions: list[BankTransaction] = []
    for index, (date_block, _, y, date_bottom) in enumerate(starts):
        next_start_y = starts[index + 1][2] if index + 1 < len(starts) else None
        end_y = next_start_y - 1 if next_start_y is not None else float("inf")
        cells = [row for row in rows if y - 8 <= row[2] < end_y]
        evidence = [cell[0].text.strip() for cell in cells]
        layout_codes: list[str] = []
        if next_start_y is not None and next_start_y < date_bottom:
            layout_codes.append("layout_row_bounds_overlap")
        if index and y < starts[index - 1][3]:
            layout_codes.append("layout_row_bounds_overlap")

        def x_bounds(block: TextBlock) -> tuple[float, float]:
            return (
                min(point.x for point in block.bounding_box.points),
                max(point.x for point in block.bounding_box.points),
            )

        numeric_cells = [(block, x, cell_y) for block, x, cell_y in cells if re.search(_AMOUNT, block.text)]
        if any(left < 790 < right for block, _, _ in numeric_cells for left, right in [x_bounds(block)]):
            layout_codes.append("layout_column_boundary_ambiguous")
        amount_block = next(
            (
                block
                for block, x, _ in numeric_cells
                if 560 <= x and x_bounds(block)[1] <= 790
            ),
            None,
        )
        balance_block = next(
            (
                block
                for block, x, _ in numeric_cells
                if 790 <= x and x_bounds(block)[1] <= 960
            ),
            None,
        )
        amount_match = re.search(_AMOUNT, amount_block.text) if amount_block is not None else None
        balance_match = re.search(_AMOUNT, balance_block.text) if balance_block is not None else None
        if amount_match is None:
            layout_codes.append("layout_missing_amount")
        if balance_match is None:
            layout_codes.append("layout_missing_balance")
        amount = _amount(amount_match.group(0)) if amount_match is not None else None
        balance = _amount(balance_match.group(0)) if balance_match is not None else None
        time = next((block.text.strip() for block, x, _ in cells if 260 <= x < 330 and re.fullmatch(r"\d{2}:\d{2}", block.text.strip())), None)
        description = next((block.text.strip() for block, x, _ in cells if 330 <= x < 560), None)
        channel = next((block.text.strip() for block, x, _ in cells if 790 <= x < 1110 and any(k in block.text for k in ("K PLUS", "K BIZ", "Internet"))), None)
        if channel is not None:
            channel = re.sub(r"^[0-9,.]+", "", channel).strip()
        is_debit = description is not None and "รับโอน" not in description and ("โอน" in description or "ค่าธรรมเนียม" in description or "ภาษีหัก" in description)
        direction = "debit" if is_debit else "credit"
        field_provenance = {"date": _field_provenance(date_block)}
        if amount_block is not None:
            field_provenance[direction] = _field_provenance(amount_block)
        if balance_block is not None:
            field_provenance["balance"] = _field_provenance(balance_block)
        transactions.append(BankTransaction(
            page_number=pages[0].page_number,
            date=date_block.text.strip(),
            time=time,
            description=description,
            debit=amount if is_debit else None,
            credit=None if is_debit else amount,
            balance=balance,
            channel=channel,
            layout_exception_codes=list(dict.fromkeys(layout_codes)),
            field_provenance=field_provenance,
            evidence=evidence,
        ))
    warnings = [] if transactions else ["no_statement_transactions_extracted"]
    document = StatementDocument(
        data=BankStatementData(
            bank=bank,
            account_number=account,
            period_start=period_match.group(1) if period_match else None,
            period_end=period_match.group(2) if period_match else None,
            opening_balance=opening_summary[0] if opening_summary else None,
            closing_balance=closing_summary[0] if closing_summary else None,
            field_provenance={
                field: summary[1]
                for field, summary in (("opening_balance", opening_summary), ("closing_balance", closing_summary))
                if summary is not None
            },
            transactions=transactions,
        ),
        warnings=warnings,
    )
    if evaluate and _apply_transaction_evaluation(
        document.data, ocr_confidence_thresholds=ocr_confidence_thresholds
    ):
        document.warnings.append("transaction_review_required")
    return document


class TransactionVisionExtractor(Protocol):
    def extract_transaction_text(self, image_bytes: bytes) -> VLMTransactionResponse: ...


def _row_png(image: Image.Image, crop: TransactionRowCrop) -> bytes:
    with crop_transaction_row(image, crop.y_start, crop.y_end) as row_image:
        output = BytesIO()
        row_image.save(output, format="PNG")
        return output.getvalue()


def extract_bank_statement_hybrid(
    pages: list[PageResult],
    page_images: Mapping[int, Image.Image],
    vision_extractor: TransactionVisionExtractor,
    *,
    ocr_confidence_thresholds: Mapping[str, float] | None = None,
    observability: StatementJobObservability | None = None,
) -> StatementDocument:
    """Merge coordinate-derived financial fields with per-page VLM row text."""
    layout_started = time.perf_counter()
    page_documents = [
        extract_bank_statement_layout(
            [page], evaluate=False, ocr_confidence_thresholds=ocr_confidence_thresholds
        )
        for page in pages
    ]
    if observability is not None:
        observability.add_stage_duration("layout", time.perf_counter() - layout_started)
    first = next(
        (document.data for document in page_documents if document.data.account_number or document.data.period_start),
        page_documents[0].data if page_documents else BankStatementData(),
    )
    transactions: list[BankTransaction] = []
    warnings = [warning for document in page_documents for warning in document.warnings]
    previous_balance: float | None = None

    for page, document in zip(pages, page_documents):
        image = page_images.get(page.page_number)
        crops = transaction_row_crops(page)
        for index, transaction in enumerate(document.data.transactions):
            numeric_accepted = accept_transaction_row(
                date=transaction.date,
                previous_balance=previous_balance,
                debit=transaction.debit,
                credit=transaction.credit,
                balance=transaction.balance,
                vlm_json_valid=True,
            )
            if not numeric_accepted and image is not None and index < len(crops):
                vlm_started = time.perf_counter()
                try:
                    if observability is not None:
                        observability.record_vlm_call()
                    vlm_data = VLMTransactionResponse.model_validate(
                        vision_extractor.extract_transaction_text(_row_png(image, crops[index]))
                    )
                    if vlm_data.status == "unreadable":
                        transaction.vlm_exception_codes.append("vlm_unreadable_output")
                    else:
                        transaction.description = vlm_data.fields.description
                        transaction.teller_no = vlm_data.fields.teller_no
                except TimeoutError:
                    transaction.vlm_exception_codes.append("vlm_timeout")
                except VLMExtractionError as error:
                    transaction.vlm_exception_codes.append(error.code)
                except ValidationError:
                    transaction.vlm_exception_codes.append("vlm_invalid_response")
                finally:
                    if observability is not None:
                        observability.add_stage_duration("vlm", time.perf_counter() - vlm_started)
            previous_balance = transaction.balance
            transactions.append(transaction)

    opening_document = next((document.data for document in page_documents if document.data.opening_balance is not None), None)
    closing_document = next((document.data for document in reversed(page_documents) if document.data.closing_balance is not None), None)
    data = BankStatementData(
        bank=first.bank,
        account_number=first.account_number,
        period_start=first.period_start,
        period_end=first.period_end,
        opening_balance=opening_document.opening_balance if opening_document else None,
        closing_balance=closing_document.closing_balance if closing_document else None,
        field_provenance={
            **(opening_document.field_provenance if opening_document else {}),
            **(closing_document.field_provenance if closing_document else {}),
        },
        transactions=transactions,
    )
    if not transactions and "no_statement_transactions_extracted" not in warnings:
        warnings.append("no_statement_transactions_extracted")
    else:
        reconciliation_started = time.perf_counter()
        review_required = _apply_transaction_evaluation(
            data, ocr_confidence_thresholds=ocr_confidence_thresholds
        )
        if observability is not None:
            observability.add_stage_duration("reconciliation", time.perf_counter() - reconciliation_started)
        if review_required:
            warnings.append("transaction_review_required")
    return StatementDocument(
        data=data,
        warnings=warnings,
    )
