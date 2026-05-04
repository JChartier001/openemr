"""OCR cross-check for VLM-extracted citations (W2_ARCHITECTURE.md §3.7).

The VLM's bbox + verbatim quote is its alibi; OCR is the cross-witness.
We never trust the VLM on faith — every document citation's quote must
substring-match the OCR text in the region overlapping the VLM's bbox.

Engine choice: rapidocr-onnxruntime (Apache-2.0, pure-Python wheels;
swap from pytesseract documented in W2_ARCHITECTURE.md §3.7).

Geometry: containment (fraction of OCR word's area inside the VLM bbox),
not symmetric IoU. Typical VLM bboxes enclose multiple small OCR words,
so symmetric IoU would reject every word — see §3.7 rationale.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

from app.extraction.normalize import PageImage
from app.schemas.citation import BBox, Citation

CONTAINMENT_THRESHOLD = 0.5
"""An OCR word is considered "inside" the VLM bbox if at least this
fraction of its area overlaps. See ``W2_ARCHITECTURE.md`` §3.7."""


@dataclass(frozen=True)
class OCRWord:
    """One OCR-detected text region (word / line) with bbox + confidence."""

    text: str
    confidence: float
    bbox: BBox  # (x0, y0, x1, y1) in page-image pixel coordinates


# RapidOCR loads ~80 MB of ONNX models; one engine per process, lazy + thread-safe.
_engine_lock = threading.Lock()
_engine: Any = None


def _get_engine() -> Any:
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                # Imported lazily so the rest of the module is importable
                # in test environments that mock OCR out entirely.
                from rapidocr_onnxruntime import RapidOCR

                _engine = RapidOCR()
    return _engine


def ocr_page(page: PageImage) -> list[OCRWord]:
    """Run OCR on one page image. Returns word/line records.

    rapidocr returns 4-corner polygons per text region; we normalize to
    axis-aligned bounding boxes (min/max of corner coords) so all
    downstream geometry uses one rectangle representation.
    """
    engine = _get_engine()
    array = np.array(page.image)
    raw = engine(array)
    result = raw[0] if isinstance(raw, tuple) else raw
    if not result:
        return []
    words: list[OCRWord] = []
    for box_corners, text, conf in result:
        xs = [p[0] for p in box_corners]
        ys = [p[1] for p in box_corners]
        words.append(
            OCRWord(
                text=str(text),
                confidence=float(conf),
                bbox=(float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))),
            )
        )
    return words


def ocr_pages(pages: list[PageImage]) -> dict[int, list[OCRWord]]:
    """Run OCR on every page. Returns a {page_number: [OCRWord, ...]} map."""
    return {page.page_number: ocr_page(page) for page in pages}


# -- Geometry helpers --------------------------------------------------------


def bbox_area(bbox: BBox) -> float:
    x0, y0, x1, y1 = bbox
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def bbox_intersection_area(a: BBox, b: BBox) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    iw = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    ih = max(0.0, min(ay1, by1) - max(ay0, by0))
    return iw * ih


def containment(inner: BBox, outer: BBox) -> float:
    """Fraction of `inner`'s area that lies within `outer`. 0.0 if either is empty."""
    inner_area = bbox_area(inner)
    if inner_area == 0.0:
        return 0.0
    return bbox_intersection_area(inner, outer) / inner_area


# -- Citation cross-check ----------------------------------------------------


@dataclass(frozen=True)
class CrossCheckResult:
    """Outcome of cross-checking one citation against OCR ground truth."""

    citation: Citation
    passed: bool
    reason: str  # human-readable for audit notes


def cross_check_citation(
    citation: Citation,
    ocr_words_by_page: dict[int, list[OCRWord]],
) -> CrossCheckResult:
    """Verify a Citation's verbatim quote appears in the OCR words near its bbox.

    Returns a passing result for non-document citations (FHIR, guideline) —
    those have no bbox to check; their source-existence verification lives
    elsewhere.
    """
    if citation.source_type != "document":
        return CrossCheckResult(
            citation, True, f"non-document citation ({citation.source_type}); no OCR check"
        )

    if citation.bbox is None:
        # Should never happen — the schema validator enforces bbox required
        # for source_type='document'. Defense-in-depth.
        return CrossCheckResult(citation, False, "document citation missing bbox")

    if not isinstance(citation.page_or_section, int):
        return CrossCheckResult(
            citation,
            False,
            f"document citation requires integer page_or_section, got "
            f"{citation.page_or_section!r}",
        )

    page_words = ocr_words_by_page.get(citation.page_or_section)
    if page_words is None:
        return CrossCheckResult(
            citation,
            False,
            f"no OCR words available for page {citation.page_or_section}",
        )

    # Step 1: filter OCR words mostly inside the VLM bbox.
    overlapping = [
        w for w in page_words if containment(w.bbox, citation.bbox) >= CONTAINMENT_THRESHOLD
    ]
    if not overlapping:
        return CrossCheckResult(
            citation,
            False,
            f"no OCR words overlap bbox {citation.bbox} "
            f"(containment >= {CONTAINMENT_THRESHOLD})",
        )

    # Step 2: concatenate in reading order (top-to-bottom, then left-to-right).
    overlapping_sorted = sorted(overlapping, key=lambda w: (w.bbox[1], w.bbox[0]))
    region_text = _normalize(" ".join(w.text for w in overlapping_sorted))
    quote_normalized = _normalize(citation.quote_or_value)

    # Step 3a: substring match.
    if quote_normalized in region_text:
        return CrossCheckResult(citation, True, "OCR text contains verbatim quote")

    # Step 3b: word-by-word fallback (handles minor reading-order shuffling).
    quote_tokens = quote_normalized.split()
    if quote_tokens and all(token in region_text for token in quote_tokens):
        return CrossCheckResult(
            citation, True, "OCR text contains every quote word (order-tolerant match)"
        )

    return CrossCheckResult(
        citation,
        False,
        f"OCR text {region_text!r} does not contain quote {quote_normalized!r}",
    )


def cross_check_all(
    citations: list[Citation],
    ocr_words_by_page: dict[int, list[OCRWord]],
) -> list[CrossCheckResult]:
    """Cross-check every citation; returns results in the same order."""
    return [cross_check_citation(c, ocr_words_by_page) for c in citations]


def _normalize(text: str) -> str:
    """Lowercase + collapse runs of whitespace to a single space."""
    return " ".join(text.lower().split())


# -- Public API for image-only callers (tests, ad-hoc OCR usage) ------------


def ocr_pil_image(image: Image.Image) -> list[OCRWord]:
    """Convenience wrapper for callers without a PageImage container."""
    return ocr_page(
        PageImage(page_number=1, width=image.width, height=image.height, image=image)
    )
