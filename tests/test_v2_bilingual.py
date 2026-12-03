from app.v2_item_evidence import recover_item_evidence


def test_parallel_labels_quantities_and_printed_gift():
    rows=recover_item_evidence('<table><tr><td>ลำดับ NO.</td><td>รายการ DESCRIPTION</td><td>จำนวน QUANTITY</td><td>ราคาต่อหน่วย UNIT PRICE</td><td>จำนวนเงิน AMOUNT</td></tr><tr><td>1</td><td>Widget</td><td>2 ชิ้น</td><td>15.00</td><td>30.00</td></tr><tr><td>2</td><td>Bonus</td><td>1 ชิ้น</td><td>แถม</td><td>แถม</td></tr></table>')
    assert len(rows)==2 and rows[0].line['quantity']==2 and rows[0].line['amount']==30
    assert rows[1].line['amount'] is None and 'printed_free_item' in rows[1].warnings
