from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal, ROUND_HALF_UP

from app.schemas import (
    PageResult,
    PartyData,
    DocumentType,
    StructuredDocument,
    TaxInvoiceData,
    TaxInvoiceItem,
    FieldQuality,
)

_NUMBER = r"[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?"


def _number(value: str) -> float | None:
    try:
        return float(value.replace(",", ""))
    except (AttributeError, ValueError):
        return None


def _money_in_text(value: str) -> float | None:
    normalized = re.sub(r"(?<=\d)[:-](?=\d{2}(?!\d))", ".", value.replace(".,", ","))
    match = re.search(r"(?<!\d)([0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{2})(?!\d)", normalized)
    return _number(match.group(1)) if match else None


def _numeric_text(value: str) -> float | None:
    normalized = re.sub(r"(?<=\d)[:-](?=\d{2}(?!\d))", ".", value.replace(".,", ","))
    match = re.fullmatch(rf"\s*({_NUMBER})(?:\s+(?:บาท|บาก|บา[ทn]))?\s*", normalized)
    return _number(match.group(1)) if match else None


def _evidence(pages: list[PageResult], value: object) -> str | None:
    if value is None:
        return None
    needle = str(value).replace(",", "")
    for page in pages:
        for line in page.extracted_text.splitlines():
            compact = line.replace(",", "")
            if needle and needle in compact:
                return line.strip()[:240]
    return None


def build_field_quality(
    data: TaxInvoiceData,
    pages: list[PageResult],
    source: str = "ocr_rule",
    warnings: list[str] | None = None,
) -> dict[str, FieldQuality]:
    warnings = warnings or []
    quality: dict[str, FieldQuality] = {}
    values = {
        "invoice_number": data.invoice_number,
        "invoice_date": data.invoice_date,
        "subtotal": data.subtotal,
        "vat_rate": data.vat_rate,
        "vat_amount": data.vat_amount,
        "grand_total": data.grand_total,
        "items": data.items,
    }
    financial_ok = (
        data.subtotal is not None
        and data.vat_amount is not None
        and data.grand_total is not None
        and abs(data.subtotal + data.vat_amount - data.grand_total) <= 0.01
    )
    for field, value in values.items():
        if value is None or value == []:
            quality[field] = FieldQuality(
                confidence=0.0,
                source="none",
                validation="missing",
            )
            continue
        if field in {"subtotal", "vat_amount", "grand_total"} and not financial_ok:
            quality[field] = FieldQuality(
                confidence=0.2,
                source=source,
                validation="financial_total_conflict",
                evidence=_evidence(pages, value),
            )
            continue
        validation = "arithmetic_passed" if field in {"subtotal", "vat_amount", "grand_total"} else "present"
        confidence = 0.95 if validation == "arithmetic_passed" else (0.85 if source == "llm_validated" else 0.9)
        quality[field] = FieldQuality(
            confidence=confidence,
            source=source,
            validation=validation,
            evidence=_evidence(pages, value) if field != "items" else None,
        )
    return quality


def sanitize_financial_data(data: TaxInvoiceData, warnings: list[str]) -> None:
    """Clear financial values when the available evidence cannot reconcile."""
    subtotal = data.subtotal
    if (
        data.vat_rate is None
        and subtotal is not None
        and subtotal != 0
        and data.vat_amount is not None
        and abs(data.vat_amount - subtotal * 0.07) <= 0.02
    ):
        data.vat_rate = 7
    if data.vat_rate is not None and 0 < data.vat_rate <= 1:
        data.vat_rate = round(data.vat_rate * 100, 4)
    if data.vat_rate is not None and data.vat_rate not in {0, 7}:
        data.vat_rate = None
        if "suspicious_vat_rate" not in warnings:
            warnings.append("suspicious_vat_rate")

    if data.subtotal is not None and data.vat_amount is not None and data.grand_total is not None:
        if abs(data.subtotal + data.vat_amount - data.grand_total) > 0.01:
            data.subtotal = None
            data.vat_amount = None
            data.grand_total = None
            if "financial_total_conflict" not in warnings:
                warnings.append("financial_total_conflict")

    gross_items = [item for item in data.items if item.amount is not None]
    if (
        data.items
        and len(gross_items) == len(data.items)
        and data.subtotal is not None
        and data.vat_amount is not None
        and data.grand_total is not None
        and data.vat_rate == 7
        and abs(sum(item.amount or 0 for item in gross_items) - data.grand_total) <= 0.05
    ):
        remaining_net = Decimal(str(data.subtotal)).quantize(Decimal("0.01"))
        remaining_vat = Decimal(str(data.vat_amount)).quantize(Decimal("0.01"))
        divisor = Decimal("1.07")
        for index, item in enumerate(gross_items):
            gross = Decimal(str(item.amount))
            if index == len(gross_items) - 1:
                net, line_vat = remaining_net, remaining_vat
            else:
                net = (gross / divisor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                line_vat = gross - net
                remaining_net -= net
                remaining_vat -= line_vat
            item.net_amount = float(net)
            item.line_vat_amount = float(line_vat)

    if data.items and data.subtotal is not None:
        complete_amounts = [
            item.net_amount if item.net_amount is not None else item.amount for item in data.items if item.amount is not None
        ]
        item_math_valid = all(
            item.quantity is None
            or item.unit_price is None
            or item.amount is None
            or abs(item.quantity * item.unit_price - item.amount) <= 0.05
            for item in data.items
        )
        item_sum_valid = len(complete_amounts) == len(data.items) and abs(
            sum(complete_amounts) - data.subtotal
        ) <= 0.05
        if not item_sum_valid:
            if "item_total_conflict" not in warnings:
                warnings.append("item_total_conflict")
        else:
            warnings[:] = [warning for warning in warnings if warning != "item_total_conflict"]
            if not item_math_valid and "item_line_conflict" not in warnings:
                warnings.append("item_line_conflict")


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


def _header_value_from_layout(
    pages: list[PageResult], label_pattern: str, value_pattern: str
) -> str | None:
    """Return a header value beside its label despite OCR's reading order."""
    positioned: list[tuple[str, float, float]] = []
    for page in pages:
        for block in page.text_blocks:
            positioned.append(
                (
                    block.text.strip(),
                    min(point.x for point in block.bounding_box.points),
                    min(point.y for point in block.bounding_box.points),
                )
            )
    for _, label_x, label_y in sorted(
        (item for item in positioned if re.search(label_pattern, item[0])), key=lambda item: item[2]
    ):
        candidates = sorted(
            (
                (text, x, y)
                for text, x, y in positioned
                if x > label_x and abs(y - label_y) <= 35 and re.fullmatch(value_pattern, text)
            ),
            key=lambda item: (abs(item[2] - label_y), item[1] - label_x),
        )
        if candidates:
            return candidates[0][0]
    return None


def _layout_amount_after_label(pages: list[PageResult], label_pattern: str) -> float | None:
    """Read an amount in the adjacent right-hand OCR column."""
    positioned: list[tuple[str, float, float]] = []
    for page in pages:
        for block in page.text_blocks:
            positioned.append(
                (
                    block.text.strip(),
                    min(point.x for point in block.bounding_box.points),
                    min(point.y for point in block.bounding_box.points),
                )
            )
    for _, label_x, label_y in sorted(
        (item for item in positioned if re.search(label_pattern, item[0])), key=lambda item: item[2]
    ):
        candidates = sorted(
            (
                (value, x, y)
                for text, x, y in positioned
                if x > label_x and abs(y - label_y) <= 60 and (value := _money_in_text(text)) is not None
            ),
            key=lambda item: (abs(item[2] - label_y), item[1] - label_x),
        )
        if candidates:
            return candidates[0][0]
    return None


def _fuel_layout_financials(pages: list[PageResult]) -> tuple[float | None, float | None, float | None]:
    """Extract fuel-document summary rows when Thai label OCR is degraded."""
    subtotal = _layout_amount_after_label(pages, r"ก่อนภา")
    vat_amount = _layout_amount_after_label(pages, r"[ภก]าษ")
    grand_total = _layout_amount_after_label(pages, r"(?:รวมทัง|รามทัง|ราวแ)")
    if subtotal is not None and vat_amount is not None and grand_total is not None:
        return subtotal, vat_amount, grand_total

    positioned: list[tuple[str, float, float]] = []
    for page in pages:
        for block in page.text_blocks:
            positioned.append(
                (
                    block.text.strip(),
                    min(point.x for point in block.bounding_box.points),
                    min(point.y for point in block.bounding_box.points),
                )
            )
    diesel_rows = [y for text, _, y in positioned if re.search(r"D[1I]ESEL", text, re.IGNORECASE)]
    if not diesel_rows:
        return subtotal, vat_amount, grand_total

    def amount_near(target_y: float, min_x: float) -> float | None:
        candidates = sorted(
            (
                (value, y)
                for text, x, y in positioned
                if x >= min_x and abs(y - target_y) <= 14 and (value := _money_in_text(text)) is not None
            ),
            key=lambda item: abs(item[1] - target_y),
        )
        return candidates[0][0] if candidates else None

    item_y = diesel_rows[-1]
    return (
        subtotal or amount_near(item_y + 35, 750),
        vat_amount or amount_near(item_y + 68, 850),
        grand_total or amount_near(item_y + 100, 750),
    )


def _insurance_layout_financials(pages: list[PageResult]) -> tuple[float | None, float | None, float | None]:
    text = "\n".join(page.extracted_text for page in pages).upper()
    if "TAX INVOICE" not in text:
        return None, None, None
    return (
        _layout_amount_after_label(pages, r"^รวมเงิน$"),
        _layout_amount_after_label(pages, r"ภาษีมูล"),
        _layout_amount_after_label(pages, r"รวมเป็นเงิน"),
    )


def _fuel_receipt_identifier(pages: list[PageResult]) -> str | None:
    positioned: list[tuple[str, float, float]] = []
    for page in pages:
        for block in page.text_blocks:
            positioned.append(
                (
                    block.text.strip(),
                    min(point.x for point in block.bounding_box.points),
                    min(point.y for point in block.bounding_box.points),
                )
            )
    if not any(re.search(r"D[1I]ESEL", text, re.IGNORECASE) for text, _, _ in positioned):
        return None
    candidates = [
        (text, y)
        for text, x, y in positioned
        if x >= 850 and y < 700 and re.fullmatch(r"(?:[A-Za-z]{0,2}[0-9]{5,}-[0-9]{3,})", text)
    ]
    return min(candidates, key=lambda item: item[1])[0] if candidates else None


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


def _buyer_phone(lines: list[str]) -> str | None:
    buyer_index = next((i for i, line in enumerate(lines) if re.search(r"(?:ชื่อ|ซื่อ)ผู้ซื้อ", line)), None)
    if buyer_index is None:
        return None
    for line in lines[buyer_index : buyer_index + 8]:
        match = re.search(r"(?<!\d)(0\d(?:[ -]?\d){7,9})(?!\d)", line)
        if match:
            return match.group(1)
    return None


def _labeled_tax_ids(lines: list[str]) -> list[str]:
    values: list[str] = []
    for line in lines:
        if not re.search(r"(?:ผู้เสีย|ผูเสีย|ภาษี|กาษี|tax\s*id|ประจำตัว)", line, re.IGNORECASE):
            continue
        for candidate in re.findall(r"(?<!\d)([0-9][0-9 -]{10,}[0-9])(?!\d)", line):
            compact = re.sub(r"\s+", "", candidate)
            if sum(char.isdigit() for char in compact) >= 10:
                values.append(compact)
    return values


def _party_tax_ids(lines: list[str], fallback: list[str]) -> tuple[str | None, str | None]:
    """Prefer the hyphenated seller tax ID seen in Thai invoice headers."""
    labeled = _labeled_tax_ids(lines)
    available = list(dict.fromkeys(labeled + fallback))
    if not available:
        return None, None
    seller = next((value for value in labeled if "-" in value), labeled[0] if labeled else available[0])
    remaining = [value for value in available if value != seller]
    buyer = remaining[0] if remaining else None
    return seller, buyer


def _value_after_label(
    blocks: list[tuple[str, float, float | None]], labels: tuple[str, ...]
) -> float | None:
    for index, (text, y, _) in enumerate(blocks):
        if not any(label in text for label in labels):
            continue
        prefer_before = any("ยอดรวม" in label for label in labels)
        nearby = sorted(
            blocks[:index] + blocks[index + 1 :],
            key=lambda item: (
                abs(item[1] - y),
                0
                if ((prefer_before and item[1] <= y) or (not prefer_before and item[1] >= y))
                else 1,
            ),
        )
        for candidate, candidate_y, _ in nearby:
            if abs(candidate_y - y) > 55:
                break
            value = _numeric_text(candidate)
            if value is not None:
                return value
    return None


def _items(pages: list[PageResult]) -> list[TaxInvoiceItem]:
    items: list[TaxInvoiceItem] = []
    for page in pages:
        blocks = [
            (
                block.text.strip(),
                min(point.y for point in block.bounding_box.points),
                min(point.x for point in block.bounding_box.points),
            )
            for block in page.text_blocks
        ]
        header = next(
            (
                (text, y)
                for text, y, _ in blocks
                if text in {"รายการ", "คำอธิบาย", "Description", "Dpeoiption"}
            ),
            None,
        )
        if header is None:
            continue
        end_y = min(
            (y for text, y, _ in blocks if any(label in text for label in ("มูลค่ารวมก่อน", "สรุป", "ยอดรวม"))),
            default=float("inf"),
        )
        candidates = [(text, y, x) for text, y, x in blocks if header[1] < y < end_y]
        for description, description_y, description_x in candidates:
            if _number(description) is not None or re.fullmatch(r"\d[\d,.]*(?:\s+\d+%?)?", description) or any(
                label in description for label in ("ผู้รับของ", "ผู้รับสินค้า", "ภาษีมูลค่าเพิ่ม", "จำนวนเงิน")
            ) or description in {
                "จำนวน", "หน่วยละ", "จำนวนเงิน", "ราคา", "ส่วนลด", "VAT", "WHT"
            } or re.fullmatch(r"\d+(?:\.\d+)?%", description):
                continue
            row_numbers = [
                (
                    value,
                    x,
                )
                for text, y, x in candidates
                if abs(y - description_y) <= 30 and x >= description_x
                and (value := _number(text)) is not None
            ]
            row_numbers.sort(key=lambda item: item[1])
            if not row_numbers:
                continue
            quantity = row_numbers[0][0] if len(row_numbers) >= 2 and row_numbers[0][0] <= 10000 else None
            unit_price = row_numbers[1][0] if quantity is not None and len(row_numbers) >= 3 else None
            items.append(
                TaxInvoiceItem(
                    description=description,
                    quantity=quantity,
                    unit_price=unit_price,
                    amount=row_numbers[-1][0],
                )
            )
    merged: list[TaxInvoiceItem] = []
    for item in items:
        continuation = re.fullmatch(r"(\d+(?:\.\d+)?)\s+(.+)", item.description or "")
        previous = merged[-1] if merged else None
        if (
            previous is not None
            and continuation is not None
            and item.amount is not None
            and previous.amount is not None
            and abs(item.amount - previous.amount) <= 0.02
            and item.unit_price is not None
            and previous.unit_price is not None
            and abs(item.unit_price - previous.unit_price) <= 0.02
        ):
            if previous.quantity is None:
                previous.quantity = float(continuation.group(1))
            continue
        merged.append(item)
    return merged


def _fuel_items(pages: list[PageResult]) -> list[TaxInvoiceItem]:
    items: list[TaxInvoiceItem] = []
    for page in pages:
        positioned = [
            (
                block.text.strip(),
                min(point.x for point in block.bounding_box.points),
                min(point.y for point in block.bounding_box.points),
            )
            for block in page.text_blocks
        ]
        for description, description_x, description_y in positioned:
            if not re.search(r"D[1I]ESEL", description, re.IGNORECASE) or not re.search(r"B/[L1]", description):
                continue
            candidates = sorted(
                (
                    (value, x, y)
                    for text, x, y in positioned
                    if x > description_x and abs(y - description_y) <= 40 and (value := _money_in_text(text)) is not None
                ),
                key=lambda item: (abs(item[2] - description_y), -item[1]),
            )
            if candidates:
                items.append(TaxInvoiceItem(description=description, amount=candidates[0][0]))
    return items


def extract_tax_invoice(pages: list[PageResult], prompt: str | None = None) -> StructuredDocument:
    blocks = _blocks(pages)
    lines = [text for text, _, _ in blocks]
    joined = "\n".join(page.extracted_text for page in pages)
    tax_ids = re.findall(r"(?<!\d)\d{13}(?!\d)", joined)
    phones = re.findall(r"(?<!\d)(0\d(?:[ -]?\d){7,9})(?!\d)", joined)
    date = _first_match(r"วันที่\s*:?\s*([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})", joined)
    date = date or _header_value_from_layout(
        pages, r"วันที|วันที่", r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}"
    )
    invoice_number = _first_match(r"(?:เลขที่|เลงที|เลที่|เลนที่)\s*([A-Za-z0-9-]+)", joined)
    invoice_number = invoice_number or _header_value_from_layout(
        pages,
        r"(?:เลขที่|เล[^\s]{0,3}(?:ที่|ที|ปี))",
        r"(?:[A-Za-z][A-Za-z0-9/-]{3,}|[ก-๙][0-9][A-Za-z0-9ก-๙/-]{3,}|[0-9][0-9/-]{7,})",
    )
    invoice_number = invoice_number or _first_match(
        r"(?:เลขที่|เล[^\s]{0,3}(?:ที่|ที|ปี))\s*:?\s*("
        r"(?:[A-Za-z][A-Za-z0-9/-]{3,}|[ก-๙][0-9][A-Za-z0-9ก-๙/-]{3,}|[0-9][0-9/-]{7,}))",
        joined,
    )
    invoice_number = invoice_number or _first_match(
        r"\b((?:IN|IV|RC|QT)-?[0-9]+(?:/[0-9]+)?)\b", joined
    )
    invoice_number = invoice_number or _fuel_receipt_identifier(pages)
    subtotal = _value_after_label(
        blocks,
        ("มูลค่ารวมก่อน", "รวมเป็นเงิน", "รวมเป็นเง็น", "มูลค่าที่คำนวณภาษี"),
    )
    vat_amount = _value_after_label(
        blocks,
        ("ภาษีมูลค่าเพิ่ม", "จำนวนภาษีมูลค่าเพิ่ม", "จำนวนภาษีนูลค่าเพิ่ม", "จำนวนภาษีนูลค่ำเพิ่ม"),
    )
    grand_total = _value_after_label(
        blocks,
        ("ยอดรวม", "จำนวนเงินรวมทั้งสิ้น", "จำนวนเงินทั้งสิ้น", "จำนวนเง็นรวมทั้งสิ้น"),
    )
    insurance_subtotal, insurance_vat_amount, insurance_grand_total = _insurance_layout_financials(pages)
    if insurance_subtotal is not None and insurance_vat_amount is not None and insurance_grand_total is not None:
        subtotal, vat_amount, grand_total = insurance_subtotal, insurance_vat_amount, insurance_grand_total
    else:
        layout_subtotal, layout_vat_amount, layout_grand_total = _fuel_layout_financials(pages)
        subtotal = subtotal or layout_subtotal
        vat_amount = vat_amount or layout_vat_amount
        grand_total = grand_total or layout_grand_total
    if subtotal is not None and vat_amount is not None:
        expected_total = subtotal + vat_amount
        if grand_total is None or abs(grand_total - expected_total) > 0.02:
            matching_totals = [
                value
                for text, _, _ in blocks
                if (value := _numeric_text(text)) is not None
                and abs(value - expected_total) <= 0.02
            ]
            grand_total = matching_totals[0] if matching_totals else None
    vat_rate = 7.0 if subtotal is not None and vat_amount is not None and abs(vat_amount - subtotal * 0.07) < 0.02 else None
    seller_tax_id, buyer_tax_id = _party_tax_ids(lines, tax_ids)
    data = TaxInvoiceData(
        invoice_number=invoice_number,
        invoice_date=date,
        seller=_party(
            lines,
            "seller",
            seller_tax_id,
            phones[0] if phones else None,
        ),
        buyer=_party(
            lines,
            "buyer",
            buyer_tax_id,
            _buyer_phone(lines),
        ),
        items=_items(pages) or _fuel_items(pages),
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
    result = StructuredDocument(
        extraction_status="partial" if missing else "completed",
        document_type=DocumentType.tax_invoice,
        data=data,
        warnings=missing + (["prompt_received"] if prompt else []),
    )
    sanitize_financial_data(data, result.warnings)
    result.field_quality = build_field_quality(data, pages, warnings=result.warnings)
    return result
