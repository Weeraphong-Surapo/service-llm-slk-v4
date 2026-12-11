import pymupdf
import pytest
from fastapi import HTTPException

from app import invoice_v2, v2_metrics, v2_split


def _pdf(n):
    doc = pymupdf.open()
    for i in range(n):
        doc.new_page().insert_text((72, 72), f'page {i + 1}')
    try:
        return doc.tobytes()
    finally:
        doc.close()


def _pages(raw):
    with pymupdf.open(stream=raw, filetype='pdf') as d:
        return [p.get_text().strip() for p in d]


def test_short_pdf_and_images_run_in_one_part():
    assert v2_split.parts(_pdf(20)) is None
    assert v2_split.parts(b'\x89PNG\r\n\x1a\nxxxx') is None


def test_long_pdf_splits_in_order_without_losing_pages():
    split = v2_split.parts(_pdf(45))
    assert [off for off, _ in split] == [0, 20, 40]
    assert [len(_pages(p)) for _, p in split] == [20, 20, 5]
    assert sum((_pages(p) for _, p in split), []) == [f'page {i}' for i in range(1, 46)]


def test_page_cap(monkeypatch):
    monkeypatch.setenv('V2_MAX_PAGES', '30')
    with pytest.raises(HTTPException) as e:
        v2_split.parts(_pdf(31))
    assert e.value.status_code == 422 and e.value.detail['error'] == 'too_many_pages'


def test_plain_results_concatenate_and_single_record_parts_become_rows():
    assert v2_split.merge_json([[{'a': 1}, {'a': 2}], {'a': 3}], [0, 2]) == [{'a': 1}, {'a': 2}, {'a': 3}]


def test_envelope_metadata_uses_document_page_numbers():
    a = {'result': [{'x': 1}], 'description_audit': [{'page': 1}], 'corrections': [{'page': 1, 'changes': [1]}],
         'ocr_verify': {'pages': 20, 'unavailable': None, 'rotated_pages': [{'page': 3, 'degrees': 90}]}}
    b = {'result': {'x': 2}, 'description_audit': [], 'corrections': [{'page': 2, 'changes': [2]}],
         'review': [{'field': 'page2.rows[0]', 'reason': 'r'}], 'review_required': True,
         'ocr_verify': {'pages': 5, 'unavailable': ['E'], 'rotated_pages': None}}
    env = v2_split.merge_json([a, b], [0, 20])
    assert env['result'] == [{'x': 1}, {'x': 2}]
    assert [c['page'] for c in env['corrections']] == [1, 22]
    assert env['review'] == [{'field': 'page22.rows[0]', 'reason': 'r'}] and env['review_required'] is True
    assert env['ocr_verify'] == {'pages': 25, 'unavailable': ['E'], 'rotated_pages': [{'page': 3, 'degrees': 90}]}
    assert a['corrections'][0]['page'] == 1  # inputs untouched


def test_text_merge_keeps_page_numbers_and_same_chunk_ids_as_one_run():
    from app.v2_text import chunk
    p = lambda n: {'page': n, 'source': 'text_layer', 'text': f'text {n}', 'confidence': None}
    a = {'engine': 'ocr', 'pages': [p(1), p(2)], 'rotated_pages': None}
    b = {'engine': 'ocr', 'pages': [p(1)], 'rotated_pages': [{'page': 1, 'degrees': 90}]}
    out = v2_split.merge_text([a, b], [0, 2], 1000, 150, 1.0)
    whole = [p(1), p(2), {**p(1), 'page': 3}]
    assert [x['page'] for x in out['pages']] == [1, 2, 3]
    assert out['chunks'] == chunk(whole, 1000, 150)
    assert out['rotated_pages'] == [{'page': 3, 'degrees': 90}] and out['text'] == 'text 1\n\ntext 2\n\ntext 1'


def test_run_extract_runs_parts_and_merges(monkeypatch):
    seen = []
    monkeypatch.setattr(invoice_v2, '_run_one', lambda raw, params: seen.append(len(_pages(raw))) or [{'n': len(seen)}] * len(_pages(raw)))
    v2_metrics.begin()
    out = invoice_v2.run_extract(_pdf(41), {'prompt': 'x'})
    assert seen == [20, 20, 1] and len(out) == 41 and out[-1] == {'n': 3}


def test_run_extract_stops_when_cancelled(monkeypatch):
    monkeypatch.setattr(invoice_v2, '_run_one', lambda raw, params: [])
    m = v2_metrics.begin(); m.cancelled = lambda: True
    with pytest.raises(HTTPException) as e:
        invoice_v2.run_extract(_pdf(25), {'prompt': 'x'})
    assert e.value.status_code == 409
