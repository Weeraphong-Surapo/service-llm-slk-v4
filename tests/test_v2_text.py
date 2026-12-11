from test_v2_validate_exceptions import _vpage

from app.v2_history import analyze
from app.v2_text import chunk, page_text


def test_page_text_keeps_reading_order_and_wide_gaps():
    pg = _vpage([('ใบกำกับภาษี', (600, 40, 900, 80), 0.9), ('บริษัท ตัวอย่าง จำกัด', (60, 40, 400, 80), 0.9),
                 ('รวมเงิน', (60, 300, 200, 330), 0.9), ('1,000.00', (800, 300, 950, 330), 0.9)])
    assert page_text(pg).split('\n') == ['บริษัท ตัวอย่าง จำกัด    ใบกำกับภาษี', 'รวมเงิน    1,000.00']


def test_chunks_stay_in_one_page_break_at_lines_and_overlap():
    text = '\n'.join(f'บรรทัดที่ {i:02d} ' + 'ก' * 20 for i in range(30))
    cs = chunk([{'page': 1, 'text': text}, {'page': 2, 'text': 'หน้าสอง'}], 200, 60)
    assert {c['page'] for c in cs} == {1, 2} and cs[-1]['text'] == 'หน้าสอง'
    p1 = [c for c in cs if c['page'] == 1]
    assert all(len(c['text']) <= 200 for c in p1)
    assert all(text[c['start']:c['end']].strip() == c['text'] for c in p1)
    assert p1[1]['start'] < p1[0]['end']          # overlap
    assert p1[-1]['end'] == len(text)              # nothing lost
    assert [c['index'] for c in cs] == list(range(len(cs))) and len({c['id'] for c in cs}) == len(cs)


def test_long_line_is_split_and_zero_size_means_no_chunks():
    cs = chunk([{'page': 1, 'text': ' '.join(['คำ'] * 400)}], 100, 20)
    assert len(cs) > 5 and all(len(c['text']) <= 100 for c in cs)


def test_history_counts_text_results():
    r = {'mode': 'text', 'pages': [{'page': 1, 'text': 'x'}, {'page': 2, 'text': '', 'warnings': ['no_text_detected']}]}
    assert analyze(r)['pages_returned'] == 2 and analyze(r)['failed_pages'] == 1 and analyze(r)['warnings_count'] == 1


def test_low_confidence_specks_are_dropped():
    pg = _vpage([('รวมเงิน 1,000.00', (60, 40, 400, 80), 0.95), ('ะล', (60, 120, 90, 150), 0.4), ('17', (600, 40, 640, 80), 0.95)])
    assert page_text(pg) == 'รวมเงิน 1,000.00    17'
