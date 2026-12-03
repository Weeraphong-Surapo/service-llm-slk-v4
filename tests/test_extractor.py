from __future__ import annotations

from app.extractor import _items, extract_tax_invoice, sanitize_financial_data
from app.schemas import BoundingBox, PageResult, Point, TextBlock


def _page(texts: list[str]) -> PageResult:
    blocks = []
    for index, text in enumerate(texts):
        y = float(index * 10)
        box = BoundingBox(
            points=[
                Point(x=0, y=y),
                Point(x=10, y=y),
                Point(x=10, y=y + 10),
                Point(x=0, y=y + 10),
            ]
        )
        blocks.append(TextBlock(text=text, confidence=0.99, bounding_box=box))
    return PageResult(
        page_number=1,
        extracted_text="\n".join(texts),
        text_blocks=blocks,
        bounding_boxes=[block.bounding_box for block in blocks],
        confidence=0.99,
    )


def test_extracts_tax_invoice_columns_without_inventing_values():
    page = _page(
        [
            "วันที่ 16/11/2563..",
            "เล่มที่.003.เลงทีRC928",
            "ซื่อผู้ายบริษัทไอแท็กซ์ อินคอเปอร์เรซัน จำกัด",
            "ที่อยู่1872 ถนนเหรียญทองแขวงทรัพย์ เบตสิน กรุงเทพมหานคร 10118",
            "เลบประจำตัวผู้เสียกาษี 0123456587698",
            "โทรศัพท์ 0899999999",
            "ซื่อผู้ซื้อนายกรนพ ศรีสวัสดิ",
            "ที่อยู่ 123 ถนนบางเสน แขวงบางเสน เขตบ่อน้ำ กรุงเทพมหานคร 10230",
            "เลขประจำตัวผู้เสียภาษี1092300098712",
            "โทรศัพท์ 0812322222",
            "รายการ",
            "1",
            "ซ็อคโกแลตเหรียญทอง",
            "1",
            "934.58",
            "934.58",
            "มูลค่ารวมก่อนเสียภาษี",
            "934.58",
            "ภาษีมูลค่าเพิ่ม (VAT)",
            "65.42",
            "ยอดรวม",
            "1,000",
        ]
    )

    result = extract_tax_invoice([page])
    data = result.data
    assert data is not None
    assert result.extraction_status == "completed"
    assert data.invoice_number == "RC928"
    assert data.invoice_date == "16/11/2563"
    assert data.seller.tax_id == "0123456587698"
    assert data.buyer.tax_id == "1092300098712"
    assert data.items[0].description == "ซ็อคโกแลตเหรียญทอง"
    assert data.subtotal == 934.58
    assert data.vat_rate == 7.0
    assert data.vat_amount == 65.42
    assert data.grand_total == 1000.0
    assert result.field_quality["grand_total"].confidence == 0.95
    assert result.field_quality["grand_total"].validation == "arithmetic_passed"
    assert result.field_quality["grand_total"].source == "ocr_rule"


def test_extracts_total_when_value_is_before_label_in_ocr_order():
    page = _page(["ยอดรวม", "1,000"])
    result = extract_tax_invoice([page])
    assert result.data is not None
    assert result.data.grand_total == 1000.0


def test_extracts_header_values_from_same_row_when_ocr_reading_order_is_interleaved():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [
        block("เลนที่", 896, 246),
        block("P12026070129", 1127, 252),
        block("วันที่", 897, 272),
        block("เลขประจำตัวผู้เสียภาษี 0125563025852", 159, 289),
        block("21/07/2026", 1130, 285),
        block("รวมเป็นเงิน", 1161, 762),
        block("7,000.00 บาท", 1384, 765),
        block("ภาษีมูลค่าเพิ่ม 7%", 1091, 804),
        block("490.00 บาท", 1406, 805),
        block("จำนวนเงินรวมทั้งสิ้น", 1069, 843),
        block("7,490.00 บาท", 1386, 851),
    ]
    page = PageResult(
        page_number=1,
        extracted_text="\n".join(block.text for block in blocks),
        text_blocks=blocks,
        bounding_boxes=[block.bounding_box for block in blocks],
        confidence=0.99,
    )

    result = extract_tax_invoice([page])

    assert result.data is not None
    assert result.data.invoice_number == "P12026070129"
    assert result.data.invoice_date == "21/07/2026"
    assert result.data.subtotal == 7000.0
    assert result.data.vat_amount == 490.0
    assert result.data.grand_total == 7490.0


def test_extracts_invoice_number_with_corrupted_label_and_thai_prefix():
    data = extract_tax_invoice([_page(["เลรุที่ : แ26000012015709"])]).data

    assert data is not None
    assert data.invoice_number == "แ26000012015709"


def test_does_not_treat_thai_description_as_invoice_number():
    data = extract_tax_invoice([_page(["เละที่ บริษัทผู้ขาย"])]).data

    assert data is not None
    assert data.invoice_number is None


def test_prefers_same_row_invoice_number_over_later_reference_number():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [
        block("เละที่", 100, 100),
        block("ใบกำกับภาษี", 100, 130),
        block("PRMV-001-2605-2-478890", 300, 106),
        block("กรมธรรม์ประกันภัยเละที่ 001-26-2100-239005", 100, 500),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(x.text for x in blocks), text_blocks=blocks, bounding_boxes=[x.bounding_box for x in blocks])

    data = extract_tax_invoice([page]).data

    assert data is not None
    assert data.invoice_number == "PRMV-001-2605-2-478890"


def test_extracts_fuel_tax_summary_from_noisy_layout_rows():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [
        block("HI DIESEL S", 300, 1050),
        block("รามทังสิน", 610, 1170),
        block("2,000.00", 880, 1171),
        block("ภาษีมูลด่าเพิม 7.00%", 593, 1204),
        block("130.84", 1000, 1215),
        block("มูลด่าก่อนภาษี", 593, 1245),
        block("1,869.16", 971, 1256),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(x.text for x in blocks), text_blocks=blocks, bounding_boxes=[x.bounding_box for x in blocks])

    data = extract_tax_invoice([page]).data

    assert data is not None
    assert data.subtotal == 1869.16
    assert data.vat_amount == 130.84
    assert data.grand_total == 2000.0


def test_extracts_fuel_receipt_summary_by_layout_when_labels_are_unreadable():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [
        block("HID1ESELS2841,34.99B/L", 620, 1017),
        block("1,200.00", 925, 1012),
        block("มูลคาสันคา : 1,121:50", 780, 1050),
        block("ภาษินูลคาเพิม7% :", 715, 1083),
        block("78.50", 961, 1080),
        block("รามเป็นเงิน:1,200.00", 782, 1118),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(x.text for x in blocks), text_blocks=blocks, bounding_boxes=[x.bounding_box for x in blocks])

    data = extract_tax_invoice([page]).data

    assert data is not None
    assert data.subtotal == 1121.5
    assert data.vat_amount == 78.5
    assert data.grand_total == 1200.0


def test_extracts_insurance_invoice_summary_from_layout_labels():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [
        block("TAX INVOICE", 740, 319),
        block("รวมเงิน", 1089, 511),
        block("47,426.00 บาท", 1367, 523),
        block("ภาษีมูลคาเพิ่ม", 1067, 579),
        block("3,319.82 ชราท", 1378, 585),
        block("รวมเป็นเงิน", 1075, 632),
        block("50,745.82 บาท", 1365, 647),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(x.text for x in blocks), text_blocks=blocks, bounding_boxes=[x.bounding_box for x in blocks])

    data = extract_tax_invoice([page]).data

    assert data is not None
    assert data.subtotal == 47426.0
    assert data.vat_amount == 3319.82
    assert data.grand_total == 50745.82


def test_extracts_fuel_receipt_top_right_identifier_without_label():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [block("T12607-02760", 873, 474), block("Hi Diesel 32.662L,36.74B/L", 583, 1000)]
    page = PageResult(page_number=1, extracted_text="\n".join(x.text for x in blocks), text_blocks=blocks, bounding_boxes=[x.bounding_box for x in blocks])

    data = extract_tax_invoice([page]).data

    assert data is not None
    assert data.invoice_number == "T12607-02760"


def test_extracts_fuel_line_item_from_shared_layout_row():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [block("Hi Diesel 32.662L,36.74B/L", 583, 1000), block("1,200.00", 925, 996)]
    page = PageResult(page_number=1, extracted_text="\n".join(x.text for x in blocks), text_blocks=blocks, bounding_boxes=[x.bounding_box for x in blocks])

    data = extract_tax_invoice([page]).data

    assert data is not None
    assert len(data.items) == 1
    assert data.items[0].description == "Hi Diesel 32.662L,36.74B/L"
    assert data.items[0].amount == 1200.0


def test_computes_pre_vat_line_amount_from_evidenced_gross_amount():
    from app.schemas import TaxInvoiceData, TaxInvoiceItem

    data = TaxInvoiceData(
        items=[TaxInvoiceItem(description="fuel", amount=1200)],
        subtotal=1121.50,
        vat_rate=7,
        vat_amount=78.50,
        grand_total=1200,
    )
    warnings = []

    sanitize_financial_data(data, warnings)

    assert data.items[0].amount == 1200
    assert data.items[0].net_amount == 1121.50
    assert data.items[0].line_vat_amount == 78.50
    assert "item_total_conflict" not in warnings


def test_extracts_grand_total_with_ocr_punctuation_artifact():
    result = extract_tax_invoice(
        [_page(["รวมเป็นเงิน", "7,000.00 บาท", "ภาษีมูลค่าเพิ่ม 7%", "490.00 บาท", "จำนวนเงินรวมทั้งสิ้น", "7.,490.00 บาn"])]
    )

    assert result.data is not None
    assert result.data.grand_total == 7490.0
    assert "missing_grand_total" not in result.warnings



def test_field_quality_marks_missing_values_without_inventing_confidence():
    result = extract_tax_invoice([_page(["ยอดรวม", "1,000"])])
    assert result.field_quality["grand_total"].confidence == 0.2
    assert result.field_quality["grand_total"].validation == "financial_total_conflict"


def test_sanitize_clears_unreconciled_financial_values():
    from app.schemas import TaxInvoiceData

    data = TaxInvoiceData(subtotal=72000, vat_amount=5040, grand_total=77040.09)
    warnings = []

    sanitize_financial_data(data, warnings)

    assert data.subtotal is None
    assert data.vat_amount is None
    assert data.grand_total is None
    assert "financial_total_conflict" in warnings


def test_sanitize_normalizes_fractional_vat_rate():
    from app.schemas import TaxInvoiceData

    data = TaxInvoiceData(vat_rate=0.07)
    warnings = []

    sanitize_financial_data(data, warnings)

    assert data.vat_rate == 7
    assert warnings == []


def test_extracts_unlabeled_buyer_tax_id_and_hyphenated_seller_phone():
    page = _page(
        [
            "โทร. 034-494234, 034-494235",
            "เลขประจำตัวผู้เสียภาษีอากร 0743538000330",
            "บริษัท แสงไทย ฟิคิ้งอุคลสาหกรรม จำกัด(สำนักงานใหญ่)",
            "0105549135760",
        ]
    )

    data = extract_tax_invoice([page]).data

    assert data is not None
    assert data.seller.tax_id == "0743538000330"
    assert data.seller.phone == "034-494234"
    assert data.buyer.tax_id == "0105549135760"
    assert data.buyer.phone is None


def test_sanitize_infers_standard_vat_rate_from_reconciled_amounts():
    from app.schemas import TaxInvoiceData

    data = TaxInvoiceData(subtotal=13999, vat_amount=979.93, grand_total=14978.93)
    warnings = []

    sanitize_financial_data(data, warnings)

    assert data.vat_rate == 7


def test_sanitize_removes_stale_item_conflict_after_reconciled_llm_items():
    from app.schemas import TaxInvoiceData, TaxInvoiceItem

    data = TaxInvoiceData(
        items=[TaxInvoiceItem(description="item", quantity=2, unit_price=50, amount=100)],
        subtotal=100,
    )
    warnings = ["item_total_conflict"]

    sanitize_financial_data(data, warnings)

    assert data.items
    assert "item_total_conflict" not in warnings


def test_layout_items_keep_direct_amount_when_unit_price_and_discount_share_a_block():
    def block(text: str, x: float, y: float) -> TextBlock:
        return TextBlock(
            text=text,
            confidence=0.99,
            bounding_box=BoundingBox(
                points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)]
            ),
        )

    blocks = [
        block("Description", 358, 900),
        block("Super Assilex Sky", 358, 970),
        block("125.00", 973, 970),
        block("38.00 10%", 1233, 970),
        block("4,275.00", 1528, 970),
        block("SUB TOTAL", 1340, 1740),
    ]
    page = PageResult(
        page_number=1,
        extracted_text="\n".join(item.text for item in blocks),
        text_blocks=blocks,
        bounding_boxes=[item.bounding_box for item in blocks],
        confidence=0.99,
    )

    items = _items([page])

    assert len(items) == 1
    assert items[0].description == "Super Assilex Sky"
    assert items[0].quantity == 125
    assert items[0].unit_price is None
    assert items[0].amount == 4275


def test_sanitize_keeps_direct_items_when_the_table_is_partial():
    from app.schemas import TaxInvoiceData, TaxInvoiceItem

    data = TaxInvoiceData(
        items=[TaxInvoiceItem(description="evidenced row", amount=4275)],
        subtotal=7695,
    )
    warnings = []

    sanitize_financial_data(data, warnings)

    assert len(data.items) == 1
    assert "item_total_conflict" in warnings
