"""Convert uploaded document bytes to page images (W2_ARCHITECTURE.md §3.5).

The format-agnostic boundary of the document-extraction pipeline. Every
supported format ends up as a list of ``PageImage`` records; the VLM,
schema validator, OCR cross-check, citation envelope, and bbox overlay
all consume page images and don't care what the original file format was.

MVP-supported MIME types:

- ``application/pdf`` — multi-page; rasterized via pypdfium2 (no system poppler).
- ``image/png`` — single page.
- ``image/jpeg`` — single page.
- ``image/tiff`` — single OR multi-page (Pillow seeks frames).

Anything else raises ``UnsupportedFormatError`` *before* any VLM call,
which the supervisor surfaces as a safe refusal. DOCX/HTML support is
Phase H (Thursday onward) and goes through a one-shot DOCX→PDF→raster
step that re-enters this same code path.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import pypdfium2 as pdfium
from PIL import Image, ImageSequence


@dataclass(slots=True)
class PageImage:
    """One normalized page from an uploaded document.

    Equality is by-identity for the underlying ``image`` (PIL.Image does
    not define content-equality); the dataclass equality therefore
    distinguishes two PageImage instances even when their bytes are
    identical, which is fine for our usage (we never compare PageImages).
    """

    page_number: int  # 1-indexed
    width: int        # pixels
    height: int       # pixels
    image: Image.Image


SUPPORTED_MIMETYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/tiff",
    }
)
"""MIME types the MVP intake-extractor accepts. Anything else raises
``UnsupportedFormatError``."""

# DPI used when rasterizing PDF pages. 200 DPI is a reasonable compromise:
# high enough that small lab values render legibly for the VLM, low enough
# that token counts (image tokens scale with pixel area) stay bounded.
PDF_RENDER_DPI: int = 200
# pypdfium2 renders at 72 DPI by default; scale = target_dpi / 72.
_PDF_RENDER_SCALE: float = PDF_RENDER_DPI / 72.0


class UnsupportedFormatError(ValueError):
    """The uploaded document's MIME type is not in ``SUPPORTED_MIMETYPES``."""

    def __init__(self, mimetype: str) -> None:
        self.mimetype = mimetype
        super().__init__(
            f"Unsupported document format: {mimetype!r}. "
            f"Supported: {sorted(SUPPORTED_MIMETYPES)}"
        )


def normalize_to_images(data: bytes, mimetype: str) -> list[PageImage]:
    """Convert document bytes to a list of page images.

    Args:
        data: Raw document bytes as returned by ``FHIRClient.get_binary``.
        mimetype: The document's MIME type, also from ``get_binary``.
            Compared case-insensitively after stripping any ``;`` parameter.

    Returns:
        List of ``PageImage`` records, one per page, in document order.
        Always at least one page (zero-page documents are not supported by
        any of the MVP formats; if PDF parsing yields no pages, an
        ``UnsupportedFormatError`` is raised since that's not a valid PDF).

    Raises:
        UnsupportedFormatError: ``mimetype`` is not in ``SUPPORTED_MIMETYPES``.
        ValueError: The bytes can't be parsed as the claimed format
            (corrupt PDF, malformed image, etc.) — Pillow / pypdfium2
            errors propagate as ``ValueError`` for caller catch-all.
    """
    bare_mimetype = mimetype.split(";", 1)[0].strip().lower()
    if bare_mimetype not in SUPPORTED_MIMETYPES:
        raise UnsupportedFormatError(bare_mimetype)
    if not data:
        raise ValueError("normalize_to_images: empty bytes")

    if bare_mimetype == "application/pdf":
        return _rasterize_pdf(data)
    return _load_image(data, bare_mimetype)


def _rasterize_pdf(data: bytes) -> list[PageImage]:
    """Render every page of a PDF to a PIL Image at PDF_RENDER_DPI."""
    pages: list[PageImage] = []
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise ValueError(f"corrupt or unreadable PDF: {exc}") from exc
    try:
        if len(pdf) == 0:
            raise ValueError("PDF has no pages")
        for page_index in range(len(pdf)):
            pdf_page = pdf[page_index]
            try:
                bitmap = pdf_page.render(scale=_PDF_RENDER_SCALE)
                image = bitmap.to_pil()
            finally:
                pdf_page.close()
            # Normalize to RGB for downstream VLM (some PDF pages render as
            # RGBA / grayscale / palette depending on their content).
            if image.mode != "RGB":
                image = image.convert("RGB")
            pages.append(
                PageImage(
                    page_number=page_index + 1,
                    width=image.width,
                    height=image.height,
                    image=image,
                )
            )
    finally:
        pdf.close()
    return pages


def _load_image(data: bytes, mimetype: str) -> list[PageImage]:
    """Load PNG/JPG/TIFF bytes into one PageImage (or many for multi-page TIFF)."""
    try:
        image = Image.open(io.BytesIO(data))
    except Exception as exc:  # PIL raises various exception types
        raise ValueError(f"unreadable {mimetype}: {exc}") from exc

    pages: list[PageImage] = []
    # Multi-page TIFF support: ImageSequence.Iterator handles single-frame
    # images too, returning just one frame.
    for frame_index, frame in enumerate(ImageSequence.Iterator(image)):
        # `frame` shares state with the source image; copy + convert before
        # storing so we don't get reference-counting surprises.
        rgb = frame.convert("RGB")
        pages.append(
            PageImage(
                page_number=frame_index + 1,
                width=rgb.width,
                height=rgb.height,
                image=rgb,
            )
        )

    if not pages:
        raise ValueError(f"{mimetype}: no frames decoded")
    return pages
