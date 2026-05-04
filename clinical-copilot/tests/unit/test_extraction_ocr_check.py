"""Unit tests for OCR cross-check (W2_ARCHITECTURE.md §3.7).

Most tests use synthetic OCRWord lists — the geometry + cross-check
logic is pure and deterministic. One smoke test runs real rapidocr on
a tiny PIL image to confirm the engine integrates correctly.
"""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from app.extraction.ocr_check import (
    CONTAINMENT_THRESHOLD,
    OCRWord,
    bbox_area,
    bbox_intersection_area,
    containment,
    cross_check_all,
    cross_check_citation,
    ocr_pil_image,
)
from app.schemas.citation import Citation

# -- Geometry primitives ------------------------------------------------------


def test_bbox_area_simple() -> None:
    assert bbox_area((0.0, 0.0, 10.0, 5.0)) == 50.0


def test_bbox_area_zero_for_degenerate() -> None:
    assert bbox_area((10.0, 10.0, 10.0, 10.0)) == 0.0
    assert bbox_area((10.0, 5.0, 0.0, 10.0)) == 0.0  # x1 < x0


def test_bbox_intersection_overlap() -> None:
    a = (0.0, 0.0, 10.0, 10.0)
    b = (5.0, 5.0, 15.0, 15.0)
    assert bbox_intersection_area(a, b) == 25.0  # 5x5


def test_bbox_intersection_no_overlap() -> None:
    a = (0.0, 0.0, 10.0, 10.0)
    b = (20.0, 20.0, 30.0, 30.0)
    assert bbox_intersection_area(a, b) == 0.0


def test_containment_full() -> None:
    inner = (5.0, 5.0, 10.0, 10.0)
    outer = (0.0, 0.0, 100.0, 100.0)
    assert containment(inner, outer) == 1.0


def test_containment_partial() -> None:
    inner = (0.0, 0.0, 10.0, 10.0)  # area 100
    outer = (5.0, 5.0, 15.0, 15.0)  # overlap 25
    assert containment(inner, outer) == 0.25


def test_containment_zero_when_disjoint() -> None:
    inner = (0.0, 0.0, 10.0, 10.0)
    outer = (50.0, 50.0, 60.0, 60.0)
    assert containment(inner, outer) == 0.0


def test_containment_zero_for_zero_area_inner() -> None:
    inner = (10.0, 10.0, 10.0, 10.0)  # degenerate
    outer = (0.0, 0.0, 100.0, 100.0)
    assert containment(inner, outer) == 0.0


# -- cross_check_citation -----------------------------------------------------


def _doc_citation(quote: str = "8.7", bbox: tuple = (100.0, 100.0, 200.0, 130.0)) -> Citation:
    return Citation(
        source_type="document",
        source_id="docref-1",
        page_or_section=1,
        field_or_chunk_id="results[0]",
        claim="HbA1c 8.7%",
        quote_or_value=quote,
        bbox=bbox,
    )


def _ocr_word(text: str, bbox: tuple, conf: float = 0.95) -> OCRWord:
    return OCRWord(text=text, confidence=conf, bbox=bbox)


def test_passes_when_quote_substring_in_overlapping_words() -> None:
    citation = _doc_citation(quote="HbA1c 8.7", bbox=(100.0, 100.0, 200.0, 130.0))
    ocr = {
        1: [
            _ocr_word("HbA1c", (105.0, 105.0, 145.0, 125.0)),
            _ocr_word("8.7", (155.0, 105.0, 180.0, 125.0)),
            _ocr_word("%", (190.0, 105.0, 199.0, 125.0)),
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert result.passed
    assert result.mode == "strict"


def test_passes_normalizes_whitespace_and_case() -> None:
    citation = _doc_citation(
        quote="HbA1c    8.7 %",  # multiple spaces
        bbox=(100.0, 100.0, 200.0, 130.0),
    )
    ocr = {
        1: [
            _ocr_word("hba1c", (105.0, 105.0, 145.0, 125.0)),
            _ocr_word("8.7", (155.0, 105.0, 180.0, 125.0)),
            _ocr_word("%", (190.0, 105.0, 199.0, 125.0)),
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert result.passed


def test_passes_word_by_word_fallback_when_order_differs() -> None:
    """If the substring match fails (reading order shuffles), the
    word-by-word fallback should still pass when every quote word is
    present in the region."""
    citation = _doc_citation(quote="HbA1c 8.7", bbox=(100.0, 100.0, 200.0, 130.0))
    # OCR returns "8.7 HbA1c" — wrong reading order via y/x quirk
    ocr = {
        1: [
            _ocr_word("8.7", (105.0, 105.0, 130.0, 125.0)),  # leftmost
            _ocr_word("HbA1c", (140.0, 105.0, 195.0, 125.0)),  # rightmost
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert result.passed


def test_fails_when_quote_not_found_anywhere_on_page() -> None:
    """Stage 1 (strict) AND Stage 2 (page-level) both miss → fail.

    OCR has the wrong value at the bbox AND the right value isn't
    anywhere on the page.
    """
    citation = _doc_citation(quote="8.7", bbox=(100.0, 100.0, 200.0, 130.0))
    ocr = {
        1: [
            _ocr_word("9.2", (105.0, 105.0, 130.0, 125.0)),  # different value, in-bbox
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert not result.passed
    assert result.mode == "failed"
    assert "not found" in result.reason


def test_falls_back_to_page_level_when_bbox_imprecise() -> None:
    """The VLM's bbox doesn't overlap any OCR words, but the verbatim
    quote IS elsewhere on the page → PASS with mode='page_level'.

    This is the common real-world case from the live VLM smoke test:
    GPT-5.2 returns plausible but pixel-imprecise bboxes.
    """
    citation = _doc_citation(quote="8.7", bbox=(100.0, 100.0, 200.0, 130.0))
    ocr = {
        1: [
            _ocr_word("HbA1c", (500.0, 500.0, 540.0, 520.0)),
            _ocr_word("8.7", (550.0, 500.0, 575.0, 520.0)),  # right value, far from VLM bbox
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert result.passed
    assert result.mode == "page_level"
    assert "bbox imprecise" in result.reason


def test_strict_preferred_over_page_level_when_both_could_match() -> None:
    """If the quote IS in the bbox region, mode is 'strict' even though
    page-level would also pass. Strict is more informative for audit."""
    citation = _doc_citation(quote="8.7", bbox=(100.0, 100.0, 200.0, 130.0))
    ocr = {
        1: [
            _ocr_word("8.7", (105.0, 105.0, 130.0, 125.0)),  # in bbox
            _ocr_word("8.7", (500.0, 500.0, 525.0, 520.0)),  # also elsewhere
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert result.passed
    assert result.mode == "strict"


def test_page_level_match_when_bbox_overlaps_unrelated_words() -> None:
    """Stage 1 finds overlapping words but none match the quote; Stage 2
    finds the quote elsewhere on the page → PASS, mode='page_level'."""
    citation = _doc_citation(quote="8.7", bbox=(100.0, 100.0, 200.0, 130.0))
    ocr = {
        1: [
            _ocr_word("Patient", (105.0, 105.0, 145.0, 125.0)),  # in bbox, wrong text
            _ocr_word("8.7", (500.0, 500.0, 525.0, 520.0)),  # right text, elsewhere
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert result.passed
    assert result.mode == "page_level"


def test_fails_when_no_ocr_for_cited_page() -> None:
    citation = _doc_citation()  # cites page 1
    ocr: dict[int, list[OCRWord]] = {2: []}  # only page 2 was OCR'd
    result = cross_check_citation(citation, ocr)
    assert not result.passed
    assert "no OCR words available for page 1" in result.reason


def test_fails_for_non_integer_page_or_section() -> None:
    citation = Citation(
        source_type="document",
        source_id="d1",
        page_or_section="Section A",  # not int — invalid for documents
        field_or_chunk_id="x",
        claim="x",
        quote_or_value="x",
        bbox=(0.0, 0.0, 10.0, 10.0),
    )
    result = cross_check_citation(citation, {})
    assert not result.passed
    assert "integer page_or_section" in result.reason


def test_passes_for_non_document_citation_no_ocr_check() -> None:
    """FHIR / guideline citations have no bbox; cross_check passes them
    through trivially. Source-existence check lives in the verifier."""
    fhir_cite = Citation(
        source_type="fhir",
        source_id="obs-1",
        field_or_chunk_id="valueQuantity.value",
        claim="A1C 8.4",
        quote_or_value="8.4",
    )
    result = cross_check_citation(fhir_cite, {})
    assert result.passed
    assert result.mode == "non_document"
    assert "non-document citation" in result.reason


def test_containment_threshold_partial_overlap_falls_back_to_page() -> None:
    """An OCR word whose containment falls below threshold is excluded
    from stage 1; stage 2 falls back to page-level. Since the word is on
    the page (just not strictly inside the bbox), this passes via the
    page-level path."""
    # OCR word straddles the edge of the VLM bbox: half inside, half outside.
    citation = _doc_citation(quote="value", bbox=(100.0, 100.0, 130.0, 130.0))  # 30x30
    ocr = {
        1: [
            # Word at (115, 100) to (155, 120) — width 40, half is x>130 (outside).
            # Containment: intersection (15x20=300) / area (40x20=800) = 0.375 < 0.5
            _ocr_word("value", (115.0, 100.0, 155.0, 120.0)),
        ]
    }
    result = cross_check_citation(citation, ocr)
    assert result.passed
    assert result.mode == "page_level"
    assert CONTAINMENT_THRESHOLD == 0.5  # pin the constant for this test's reasoning


def test_cross_check_all_returns_per_citation_results() -> None:
    citations = [
        _doc_citation(quote="8.7", bbox=(100.0, 100.0, 130.0, 120.0)),
        _doc_citation(quote="missing", bbox=(200.0, 200.0, 230.0, 220.0)),
    ]
    ocr = {1: [_ocr_word("8.7", (105.0, 105.0, 125.0, 115.0))]}
    results = cross_check_all(citations, ocr)
    assert len(results) == 2
    assert results[0].passed
    assert not results[1].passed


# -- Real-engine smoke test --------------------------------------------------


def test_rapidocr_engine_reads_text_from_synthetic_image() -> None:
    """Smoke test: real rapidocr on a small synthetic image with known text.

    Verifies the engine integrates correctly (model loads, returns bboxes
    + text + confidence in the expected shape). Uses a black-on-white PIL
    drawing of a known string and confirms OCR sees it.
    """
    img = Image.new("RGB", (400, 100), "white")
    draw = ImageDraw.Draw(img)
    # Use a default font so the test doesn't depend on platform font paths.
    try:
        font = ImageFont.truetype("Helvetica", 36)
    except OSError:
        font = ImageFont.load_default()
    draw.text((20, 20), "HbA1c 8.7", fill="black", font=font)

    words = ocr_pil_image(img)
    # Real OCR may produce multiple words ("HbA1c", "8.7") or one merged
    # result depending on the model's segmentation. Either way, both
    # tokens should appear in the OCR text union.
    all_text = " ".join(w.text for w in words).lower()
    assert "hba1c" in all_text
    assert "8.7" in all_text
    # Sanity-check bbox shape: 4 finite floats per word.
    for w in words:
        assert len(w.bbox) == 4
        x0, y0, x1, y1 = w.bbox
        assert x0 < x1
        assert y0 < y1
        assert 0.0 <= w.confidence <= 1.0
