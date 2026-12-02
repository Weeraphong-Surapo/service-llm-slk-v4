import pytest

from app.schemas import BoundingBox, PageResult, Point, TextBlock
from app.statement import extract_bank_statement_hybrid, extract_bank_statement_layout


def _block(text: str, confidence: float, x: float = 10, y: float = 10) -> TextBlock:
    return TextBlock(
        text=text,
        confidence=confidence,
        bounding_box=BoundingBox(
            points=[
                Point(x=x, y=y),
                Point(x=x + 10, y=y),
                Point(x=x + 10, y=y + 10),
                Point(x=x, y=y + 10),
            ]
        ),
    )


def _page(*blocks: TextBlock, extracted_text: str | None = None) -> PageResult:
    return PageResult(
        page_number=1,
        extracted_text=extracted_text if extracted_text is not None else "\n".join(block.text for block in blocks),
        text_blocks=list(blocks),
        bounding_boxes=[block.bounding_box for block in blocks],
        confidence=0.99,
    )


@pytest.mark.parametrize(
    ("header", "code", "name"),
    [
        ("KASIKORNBANK", "KBANK", "Kasikornbank"),
        ("Siam Commercial Bank", "SCB", "Siam Commercial Bank"),
        ("Bangkok Bank", "BBL", "Bangkok Bank"),
        ("KRUNGTHAI BANK", "KTB", "Krungthai Bank"),
        ("Bank of Ayudhya", "BAY", "Bank of Ayudhya"),
    ],
)
def test_layout_bank_detection_uses_matching_header_textblock_as_provenance(header, code, name):
    header_block = _block(header, 0.73)

    document = extract_bank_statement_layout([_page(header_block)])

    assert document.data.bank.code == code
    assert document.data.bank.name == name
    assert document.data.bank.confidence == header_block.confidence
    assert document.data.bank.source == "ocr"
    assert document.data.bank.evidence == header_block.text
    assert document.data.bank.bounding_box == header_block.bounding_box
    assert document.data.bank.review_required is False


def test_bank_detection_ignores_unproven_extracted_text_without_a_matching_textblock():
    document = extract_bank_statement_layout(
        [_page(_block("statement header", 0.99), extracted_text="KASIKORNBANK")]
    )

    assert document.data.bank.code is None
    assert document.data.bank.name is None
    assert document.data.bank.confidence is None
    assert document.data.bank.source is None
    assert document.data.bank.evidence is None
    assert document.data.bank.bounding_box is None
    assert document.data.bank.review_required is True


def test_hybrid_response_carries_bank_metadata_from_the_first_matching_header_block():
    header_block = _block("ธนาคารกสิกรไทย", 0.81)

    document = extract_bank_statement_hybrid([_page(header_block)], {}, object())

    assert document.data.bank.code == "KBANK"
    assert document.data.bank.name == "Kasikornbank"
    assert document.data.bank.confidence == 0.81
    assert document.data.bank.source == "ocr"
    assert document.data.bank.evidence == "ธนาคารกสิกรไทย"
    assert document.data.bank.bounding_box == header_block.bounding_box


@pytest.mark.parametrize("header", ["Krungthai", "กรงไทย"])
def test_ktb_aliases_identify_the_header_ocr_block(header):
    header_block = _block(header, 0.81, x=198, y=93)

    document = extract_bank_statement_layout([_page(header_block)])

    assert document.data.bank.code == "KTB"
    assert document.data.bank.name == "Krungthai Bank"
    assert document.data.bank.evidence == header
    assert document.data.bank.bounding_box == header_block.bounding_box
