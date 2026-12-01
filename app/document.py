from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings


class DocumentValidationError(ValueError):
    pass


def detect_document_kind(path: Path, filename: str | None, content_type: str | None) -> str:
    with path.open("rb") as stream:
        signature = stream.read(12)
    suffix = Path(filename or "").suffix.lower()
    if signature.startswith(b"%PDF-"):
        return "pdf"
    if signature.startswith(b"\xff\xd8\xff"):
        return "image"
    if signature.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image"
    if suffix == ".pdf" or content_type == "application/pdf":
        raise DocumentValidationError("File is declared as PDF but has no valid PDF signature")
    raise DocumentValidationError("Only PDF, JPEG, and PNG files are supported")


def _checked_image(image: Image.Image, settings: Settings) -> Image.Image:
    width, height = image.size
    if width < 1 or height < 1 or width * height > settings.max_image_pixels:
        raise DocumentValidationError(
            f"Image exceeds pixel limit ({width}x{height}; max {settings.max_image_pixels})"
        )
    prepared = ImageOps.autocontrast(ImageOps.grayscale(image), cutoff=1).convert("RGB")
    if max(width, height) >= 100 and settings.image_scale > 1.0:
        scaled_size = (round(width * settings.image_scale), round(height * settings.image_scale))
        if scaled_size[0] * scaled_size[1] <= settings.max_image_pixels:
            prepared = prepared.resize(scaled_size, Image.Resampling.LANCZOS)
    return prepared


def iter_document_pages(path: Path, kind: str, settings: Settings) -> Iterator[tuple[int, Image.Image]]:
    if kind == "image":
        try:
            with Image.open(path) as source:
                source.verify()
            with Image.open(path) as source:
                yield 1, _checked_image(source, settings)
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise DocumentValidationError(f"Invalid or unsafe image: {exc}") from exc
        return

    try:
        document = pymupdf.open(path)
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise DocumentValidationError(f"Invalid PDF: {exc}") from exc

    try:
        if document.needs_pass:
            raise DocumentValidationError("Password-protected PDFs are not supported")
        page_count = document.page_count
        if page_count < 1:
            raise DocumentValidationError("PDF contains no pages")
        if page_count > settings.max_pages:
            raise DocumentValidationError(
                f"PDF has {page_count} pages; maximum is {settings.max_pages}"
            )
        scale = settings.render_dpi / 72.0
        matrix = pymupdf.Matrix(scale, scale)
        for index in range(page_count):
            page = document.load_page(index)
            pixmap = page.get_pixmap(matrix=matrix, alpha=False, colorspace=pymupdf.csRGB)
            if pixmap.width * pixmap.height > settings.max_image_pixels:
                raise DocumentValidationError(
                    f"Rendered page {index + 1} exceeds pixel limit "
                    f"({pixmap.width}x{pixmap.height})"
                )
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            yield index + 1, image
    finally:
        document.close()
