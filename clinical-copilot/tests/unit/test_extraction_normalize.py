"""Unit tests for normalize_to_images.

Uses the synthetic fixtures in eval/fixtures/{intake-forms,lab-results}/
so the test reflects the real document mix the agent will see.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from app.extraction import (
    SUPPORTED_MIMETYPES,
    PageImage,
    UnsupportedFormatError,
    normalize_to_images,
)

FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"
LAB_PDF = FIXTURES / "lab-results" / "p01-chen-lipid-panel.pdf"
INTAKE_PDF = FIXTURES / "intake-forms" / "p01-chen-intake-typed.pdf"
INTAKE_PNG = FIXTURES / "intake-forms" / "p03-reyes-intake.png"
LAB_PNG = FIXTURES / "lab-results" / "p03-reyes-hba1c.png"


def _make_png(width: int = 100, height: int = 50, color: str = "white") -> bytes:
    """Build an in-memory PNG (avoids fixture dependency for some tests)."""
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg(width: int = 100, height: int = 50, color: str = "white") -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_tiff(pages: int = 1, width: int = 100, height: int = 50) -> bytes:
    """Build a multi-page TIFF in memory."""
    images = [Image.new("RGB", (width, height), c) for c in ["white", "black", "gray"][:pages]]
    buf = io.BytesIO()
    if len(images) == 1:
        images[0].save(buf, format="TIFF")
    else:
        images[0].save(buf, format="TIFF", save_all=True, append_images=images[1:])
    return buf.getvalue()


# -- PDF path -----------------------------------------------------------------


def test_pdf_lab_fixture_renders_to_pages() -> None:
    pages = normalize_to_images(LAB_PDF.read_bytes(), "application/pdf")
    assert len(pages) >= 1
    assert all(isinstance(p, PageImage) for p in pages)
    assert pages[0].page_number == 1
    assert pages[0].width > 0
    assert pages[0].height > 0
    assert pages[0].image.mode == "RGB"


def test_pdf_intake_fixture_renders_multiple_pages() -> None:
    """The Chen intake fixture is multi-page (3 pages); confirm all render
    with sequential 1-indexed page_numbers."""
    pages = normalize_to_images(INTAKE_PDF.read_bytes(), "application/pdf")
    assert len(pages) >= 2
    assert [p.page_number for p in pages] == list(range(1, len(pages) + 1))


def test_pdf_renders_at_expected_dpi() -> None:
    """Spot-check render resolution: a US Letter page (8.5x11in) at 200 DPI
    should yield ~1700x2200 px (within tolerance for content trimming)."""
    pages = normalize_to_images(LAB_PDF.read_bytes(), "application/pdf")
    p = pages[0]
    # Expect "around" 1700x2200; allow a wide tolerance because the source
    # PDF's actual page size may differ slightly from US Letter.
    assert 1500 < p.width < 1900, f"width {p.width} out of expected band"
    assert 2000 < p.height < 2400, f"height {p.height} out of expected band"


def test_corrupt_pdf_raises_value_error() -> None:
    with pytest.raises(ValueError, match=r"(corrupt|unreadable) PDF"):
        normalize_to_images(b"%PDF-1.7\nthis is not a valid pdf", "application/pdf")


# -- PNG / JPEG paths ---------------------------------------------------------


def test_png_fixture_loads_as_single_page() -> None:
    pages = normalize_to_images(INTAKE_PNG.read_bytes(), "image/png")
    assert len(pages) == 1
    assert pages[0].page_number == 1
    assert pages[0].image.mode == "RGB"


def test_lab_png_fixture_loads() -> None:
    pages = normalize_to_images(LAB_PNG.read_bytes(), "image/png")
    assert len(pages) == 1


def test_synthetic_png() -> None:
    pages = normalize_to_images(_make_png(width=400, height=300), "image/png")
    assert len(pages) == 1
    assert pages[0].width == 400
    assert pages[0].height == 300


def test_synthetic_jpeg() -> None:
    pages = normalize_to_images(_make_jpeg(width=400, height=300), "image/jpeg")
    assert len(pages) == 1
    assert pages[0].width == 400
    assert pages[0].height == 300


def test_corrupt_png_raises_value_error() -> None:
    with pytest.raises(ValueError, match=r"unreadable"):
        normalize_to_images(b"not a png", "image/png")


# -- TIFF (multi-frame) -------------------------------------------------------


def test_tiff_single_page() -> None:
    pages = normalize_to_images(_make_tiff(pages=1), "image/tiff")
    assert len(pages) == 1


def test_tiff_multipage() -> None:
    pages = normalize_to_images(_make_tiff(pages=3), "image/tiff")
    assert len(pages) == 3
    assert [p.page_number for p in pages] == [1, 2, 3]


# -- MIME parsing -------------------------------------------------------------


def test_mimetype_with_charset_parameter_accepted() -> None:
    """`Content-Type: image/png; charset=binary` should be normalized."""
    pages = normalize_to_images(_make_png(), "image/png; charset=binary")
    assert len(pages) == 1


def test_mimetype_case_insensitive() -> None:
    pages = normalize_to_images(_make_png(), "Image/PNG")
    assert len(pages) == 1


# -- Unsupported / error paths ------------------------------------------------


@pytest.mark.parametrize(
    "mimetype",
    [
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",  # docx
        "text/html",
        "image/heic",
        "image/webp",
        "application/octet-stream",
        "text/plain",
    ],
)
def test_unsupported_mimetype_raises(mimetype: str) -> None:
    with pytest.raises(UnsupportedFormatError) as exc_info:
        normalize_to_images(b"some bytes", mimetype)
    assert exc_info.value.mimetype == mimetype.split(";", 1)[0].strip().lower()
    assert "Unsupported document format" in str(exc_info.value)


def test_unsupported_format_error_lists_supported_mimetypes() -> None:
    try:
        normalize_to_images(b"x", "application/zip")
    except UnsupportedFormatError as exc:
        msg = str(exc)
        for supported in SUPPORTED_MIMETYPES:
            assert supported in msg


def test_empty_bytes_raises() -> None:
    with pytest.raises(ValueError, match="empty bytes"):
        normalize_to_images(b"", "application/pdf")


def test_supported_mimetypes_constant_is_frozen() -> None:
    """Caller code may inspect SUPPORTED_MIMETYPES; ensure it can't be mutated."""
    assert isinstance(SUPPORTED_MIMETYPES, frozenset)
    with pytest.raises(AttributeError):
        SUPPORTED_MIMETYPES.add("application/postscript")  # type: ignore[attr-defined]
