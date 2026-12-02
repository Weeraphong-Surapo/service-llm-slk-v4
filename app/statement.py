from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, Field

from app.schemas import PageResult

_AMOUNT = r"[0-9][0-9,]*\.\d{2}"
_DATE = r"\d{2}-\d{2}-\d{2}"


class BankTransaction(BaseModel):
    date: str
    time: str | None = None
    description: str | None = None
    debit: float | None = None
    credit: float | None = None
    balance: float | None = None
    channel: str | None = None
    evidence: list[str] = Field(default_factory=list)


class BankStatementData(BaseModel):
    account_number: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    transactions: list[BankTransaction] = Field(default_factory=list)


@dataclass
class StatementDocument:
    data: BankStatementData
    warnings: list[str]


def _amount(value: str) -> float:
    return float(value.replace(",", ""))


def _header_value(lines: list[str], label: str) -> str | None:
    for index, line in enumerate(lines):
        if label in line:
            for candidate in lines[index + 1 : index + 4]:
                if candidate.strip():
                    return candidate.strip()
    return None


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
    if not transactions:
        warnings.append("no_statement_transactions_extracted")
    return StatementDocument(
        data=BankStatementData(
            account_number=account_number,
            period_start=period_match.group(1) if period_match else None,
            period_end=period_match.group(2) if period_match else None,
            transactions=transactions,
        ),
        warnings=warnings,
    )
