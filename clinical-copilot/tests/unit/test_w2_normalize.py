"""Week 2 document normalization tests."""

from __future__ import annotations

import base64
import io

import pytest

from app.extraction.normalize import DOCX_MIME_TYPE, UnsupportedFormatError, normalize_to_images

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)

_MINIMAL_PDF = (
    b"%PDF-1.1\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 72 72]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n"
    b"%%EOF"
)


def test_normalize_png_to_page_image() -> None:
    pytest.importorskip("PIL")
    pages = normalize_to_images(_PNG_1X1, "image/png")
    assert len(pages) == 1
    assert pages[0].page_number == 1
    assert pages[0].content_type == "image/png"
    assert pages[0].width == 1
    assert pages[0].height == 1


@pytest.mark.parametrize("mimetype,format_name", [("image/jpeg", "JPEG"), ("image/tiff", "TIFF")])
def test_normalize_common_image_formats(mimetype: str, format_name: str) -> None:
    image_module = pytest.importorskip("PIL.Image")
    image = image_module.new("RGB", (2, 3), color=(255, 255, 255))
    out = io.BytesIO()
    image.save(out, format=format_name)

    pages = normalize_to_images(out.getvalue(), mimetype)

    assert len(pages) == 1
    assert pages[0].content_type == "image/png"
    assert pages[0].width == 2
    assert pages[0].height == 3


def test_normalize_pdf_to_page_image() -> None:
    pytest.importorskip("pypdfium2")
    pages = normalize_to_images(_MINIMAL_PDF, "application/pdf")
    assert len(pages) == 1
    assert pages[0].page_number == 1
    assert pages[0].content_type == "image/png"
    assert pages[0].width > 0
    assert pages[0].height > 0


def test_normalize_pdf_sniffs_openemr_misclassified_mimetype() -> None:
    pytest.importorskip("pypdfium2")
    pages = normalize_to_images(_MINIMAL_PDF, "application/dicom")
    assert len(pages) == 1
    assert pages[0].content_type == "image/png"


def test_normalize_docx_requires_libreoffice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.extraction.normalize.shutil.which", lambda _name: None)

    with pytest.raises(UnsupportedFormatError, match="LibreOffice is required"):
        normalize_to_images(b"not-a-real-docx", DOCX_MIME_TYPE)


def test_normalize_rejects_unsupported_format() -> None:
    with pytest.raises(UnsupportedFormatError, match="unsupported document format"):
        normalize_to_images(b"spreadsheet", "application/vnd.ms-excel")
