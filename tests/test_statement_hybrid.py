from app.statement import transaction_row_crops
from app.schemas import BoundingBox, PageResult, Point, TextBlock


def test_transaction_row_crops_keep_rows_separate():
    def block(text: str, x: float, y: float) -> TextBlock:
        box = BoundingBox(points=[Point(x=x, y=y), Point(x=x + 10, y=y), Point(x=x + 10, y=y + 10), Point(x=x, y=y + 10)])
        return TextBlock(text=text, confidence=0.99, bounding_box=box)

    blocks = [
        block("01-02-25", 190, 564), block("369,685.00", 658, 570), block("369,931.72", 833, 575),
        block("20-02-25", 188, 595), block("369,685.00", 617, 602), block("246.72", 861, 605),
    ]
    page = PageResult(page_number=1, extracted_text="\n".join(item.text for item in blocks), text_blocks=blocks, bounding_boxes=[item.bounding_box for item in blocks], confidence=0.99)

    rows = transaction_row_crops(page)

    assert len(rows) == 2
    assert rows[0].y_start < rows[0].y_end <= rows[1].y_start
