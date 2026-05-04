"""Document extraction pipeline (W2_ARCHITECTURE.md §3).

Public re-exports:

- ``normalize_to_images`` (Phase B5): the format-agnostic boundary that
  converts uploaded PDF/PNG/JPG/TIFF bytes into a list of page images.
  Everything downstream of this point assumes page images.
- ``PageImage``: typed container for one normalized page (image + page
  number + dimensions).
- ``UnsupportedFormatError``: raised when the upload's MIME type is not
  in the MVP-supported set.
"""

from __future__ import annotations

from app.extraction.normalize import (
    SUPPORTED_MIMETYPES,
    PageImage,
    UnsupportedFormatError,
    normalize_to_images,
)
from app.extraction.ocr_check import (
    CrossCheckResult,
    OCRWord,
    cross_check_all,
    cross_check_citation,
    ocr_page,
    ocr_pages,
)

__all__ = [
    "SUPPORTED_MIMETYPES",
    "CrossCheckResult",
    "OCRWord",
    "PageImage",
    "UnsupportedFormatError",
    "cross_check_all",
    "cross_check_citation",
    "normalize_to_images",
    "ocr_page",
    "ocr_pages",
]
