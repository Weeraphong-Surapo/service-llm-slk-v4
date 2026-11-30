from __future__ import annotations

import io

import pymupdf
import pytest
from PIL import Image

from app.config import Settings
from app.document import DocumentValidationError, detect_document_kind, iter_document_pages


def test_pdf_is_rendered_one_page_at_a_time(tmp_path):
    path = tmp_path / "sample.pdf"
    document = pymupdf.open()
    document.new_page(width=100, height=100).insert_text((10, 20), "page one")
    document.new_page(width=100, height=100).insert_text((10, 20), "page two")
    document.save(path)
    document.close()

    assert detect_document_kind(path, "sample.pdf", "application/pdf") == "pdf"
    pages = list(iter_document_pages(path, "pdf", Settings(render_dpi=72, max_pages=2)))
    assert [number for number, _ in pages] == [1, 2]
    assert all(image.mode == "RGB" for _, image in pages)
    for _, image in pages:
        image.close()


def test_pdf_page_limit_is_enforced(tmp_path):
    path = tmp_path / "too-many.pdf"
    document = pymupdf.open()
    document.new_page()
    document.new_page()
    document.save(path)
    document.close()

    with pytest.raises(DocumentValidationError, match="maximum is 1"):
        list(iter_document_pages(path, "pdf", Settings(max_pages=1)))


def test_png_signature_and_page(tmp_path):
    path = tmp_path / "image.png"
    buffer = io.BytesIO()
    Image.new("RGB", (20, 10), "white").save(buffer, format="PNG")
    path.write_bytes(buffer.getvalue())
    assert detect_document_kind(path, "image.png", "image/png") == "image"
    pages = list(iter_document_pages(path, "image", Settings()))
    assert pages[0][0] == 1
    assert pages[0][1].size == (20, 10)
    pages[0][1].close()
