"""PDF text-layer citation bbox refinement tests."""

from __future__ import annotations

from app.extraction.pdf_text_bboxes import (
    TextPage,
    refine_citation_bboxes_from_text_pages,
)


def test_refine_citation_bboxes_from_text_layer_moves_stale_model_box_to_text_row() -> None:
    payload = {
        "results": [
            {
                "test_name": "HDL Cholesterol",
                "value": 48.0,
                "reference_range": "Female >=50; Optimal >=60",
                "citation": {
                    "source_type": "document",
                    "source_id": "doc-1",
                    "page_or_section": 1,
                    "field_or_chunk_id": "lipid_panel_hdl",
                    "claim": "HDL Cholesterol result and reference range",
                    "quote_or_value": "HDL Cholesterol 48 L; Female >=50 Optimal >=60",
                    "bbox": [0.08, 0.55, 0.92, 0.63],
                },
            },
            {
                "test_name": "Non-HDL Cholesterol",
                "value": 184.0,
                "reference_range": "Goal <130 (Total - HDL)",
                "citation": {
                    "source_type": "document",
                    "source_id": "doc-1",
                    "page_or_section": 1,
                    "field_or_chunk_id": "lipid_panel_non_hdl",
                    "claim": "Non-HDL Cholesterol result and reference range",
                    "quote_or_value": "Non-HDL Cholesterol 184 H; Goal <130 (Total - HDL)",
                    "bbox": [0.08, 0.81, 0.92, 0.90],
                },
            }
        ]
    }
    page = _text_page(
        [
            "Cholesterol, Total        232 H     Desirable <200",
            "HDL Cholesterol          48 L      Female >=50",
            "LDL Cholesterol, Calculated 158 H  Optimal <100",
            "Triglycerides            178 H     Normal <150",
            "Non-HDL Cholesterol      184 H     Goal <130 (Total - HDL)",
            "statin therapy in patients with diabetes mellitus and ASCVD risk factors.",
        ]
    )

    refined = refine_citation_bboxes_from_text_pages(payload, [page])

    hdl_bbox = refined["results"][0]["citation"]["bbox"]
    assert 0.20 < hdl_bbox[1] < 0.35
    assert hdl_bbox[0] < 0.10
    assert hdl_bbox[2] > 0.55

    non_hdl_bbox = refined["results"][1]["citation"]["bbox"]
    assert non_hdl_bbox[1] < 0.65
    assert non_hdl_bbox[3] < 0.70
    assert non_hdl_bbox[2] > 0.60
    assert payload["results"][1]["citation"]["bbox"] == [0.08, 0.81, 0.92, 0.90]


def _text_page(lines: list[str]) -> TextPage:
    text_parts: list[str] = []
    char_boxes: list[tuple[float, float, float, float] | None] = []
    width = 100.0
    height = 100.0
    for line_index, line in enumerate(lines):
        top_from_top = 10.0 + line_index * 12.0
        top = height - top_from_top
        bottom = top - 6.0
        for column, char in enumerate(line):
            text_parts.append(char)
            if char.isspace():
                char_boxes.append(None)
            else:
                left = 5.0 + column * 1.2
                char_boxes.append((left, bottom, left + 1.0, top))
        text_parts.append("\n")
        char_boxes.append(None)
    return TextPage(
        text="".join(text_parts),
        width=width,
        height=height,
        char_boxes=tuple(char_boxes),
    )
