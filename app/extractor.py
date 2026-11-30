from __future__ import annotations

import re
from collections.abc import Iterable

from app.schemas import (
    PageResult,
    PartyData,
    DocumentType,
    StructuredDocument,
    TaxInvoiceData,
    TaxInvoiceItem,
)

_NUMBER = r"[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?"


def _number(value: str) -> float | None:
    try:
        return float(value.replace(",", ""))
    except (AttributeError, ValueError):
        return None


def _blocks(pages: Iterable[PageResult]) -> list[tuple[str, float, float | None]]:
    output: list[tuple[str, float, float | None]] = []
    for page in pages:
        for block in page.text_blocks:
            y = min(point.y for point in block.bounding_box.points)
            output.append((block.text.strip(), y, block.confidence))
    return sorted(output, key=lambda item: item[1])


def _first_match(pattern: str, text: str, flags: int = 0) -> str | None:
    match = re.search(pattern, text, flags)
    return match.group(1).strip() if match else None


def _party(lines: list[str], role: str, tax_id: str | None, phone: str | None) -> PartyData:
    if role == "seller":
        label = r"(?:ชื่อ|ซื่อ)ผู้(?:ขาย|าย)"
    else:
        label = r"(?:ชื่อ|ซื่อ)ผู้ซื้อ"
    index = next((i for i, line in enumerate(lines) if re.search(label, line)), None)
    if index is None:
        return PartyData(tax_id=tax_id, phone=phone)
    name = re.sub(label, "", lines[index], count=1).strip(" :") or None
    address = None
    if index + 1 < len(lines) and "ที่อยู่" in lines[index + 1]:
        address = re.sub(r"^ที่อยู่\s*", "", lines[index + 1]).strip() or None
    return PartyData(name=name, tax_id=tax_id, address=address, phone=phone)


def _value_after_label(blocks: list[tuple[str, float, float | None]], label: str) -> float | None:
    for index, (text, y, _) in enumerate(blocks):
        if label not in text:
            continue
        for candidate, candidate_y, _ in blocks[index + 1 :]:
            if candidate_y - y > 70:
                break
            value = _first_match(rf"^({_NUMBER})$", candidate)
            if value is not None:
                return _number(value)
    return None


def _items(blocks: list[tuple[str, float, float | None]]) -> list[TaxInvoiceItem]:
    header_y = next((y for text, y, _ in blocks if text == "รายการ"), None)
    total_y = next((y for text, y, _ in blocks if "มูลค่ารวมก่อน" in text), None)
    if header_y is None:
        return []
    end_y = total_y if total_y is not None else float("inf")
    candidates = [(text, y) for text, y, _ in blocks if header_y < y < end_y]
    descriptions = [text for text, _ in candidates if not re.fullmatch(r"\d+(?:\.\d+)?", text)]
    descriptions = [
        text for text in descriptions if text not in {"จำนวน", "หน่วยละ", "จำนวนเงิน"}
    ]
    numeric = [_number(text) for text, _ in candidates if _number(text) is not None]
    if not descriptions or len(numeric) < 3:
        return []
    return [
        TaxInvoiceItem(
            description=descriptions[0],
            quantity=numeric[0],
            unit_price=numeric[-2],
            amount=numeric[-1],
        )
    ]


def extract_tax_invoice(pages: list[PageResult]) -> StructuredDocument:
    blocks = _blocks(pages)
    lines = [text for text, _, _ in blocks]
    joined = "\n".join(lines)
    tax_ids = re.findall(r"(?<!\d)\d{13}(?!\d)", joined)
    phones = re.findall(r"(?<!\d)0\d{8,9}(?!\d)", joined)
    date = _first_match(r"วันที่\s*([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})", joined)
    invoice_number = _first_match(r"(?:เลขที่|เลงที)\s*([A-Za-z0-9-]+)", joined)
    subtotal = _value_after_label(blocks, "มูลค่ารวมก่อน")
    vat_amount = _value_after_label(blocks, "ภาษีมูลค่าเพิ่ม")
    grand_total = _value_after_label(blocks, "ยอดรวม")
    vat_rate = 7.0 if subtotal is not None and vat_amount is not None and abs(vat_amount - subtotal * 0.07) < 0.02 else None
    data = TaxInvoiceData(
        invoice_number=invoice_number,
        invoice_date=date,
        seller=_party(lines, "seller", tax_ids[0] if tax_ids else None, phones[0] if phones else None),
        buyer=_party(
            lines,
            "buyer",
            tax_ids[1] if len(tax_ids) > 1 else None,
            phones[1] if len(phones) > 1 else None,
        ),
        items=_items(blocks),
        subtotal=subtotal,
        vat_rate=vat_rate,
        vat_amount=vat_amount,
        grand_total=grand_total,
    )
    missing = []
    for field, value in {
        "invoice_date": date,
        "invoice_number": invoice_number,
        "subtotal": subtotal,
        "vat_amount": vat_amount,
        "grand_total": grand_total,
    }.items():
        if value is None:
            missing.append(f"missing_{field}")
    return StructuredDocument(
        extraction_status="partial" if missing else "completed",
        document_type=DocumentType.tax_invoice,
        data=data,
        warnings=missing,
    )
