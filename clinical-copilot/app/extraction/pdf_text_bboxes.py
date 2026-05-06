"""Refine document citation bounding boxes from searchable PDF text."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

PdfBox = tuple[float, float, float, float]
NormBox = tuple[float, float, float, float]

_SPLIT_RE = re.compile(r"[;\n\r/]+")


@dataclass(frozen=True, slots=True)
class TextPage:
    text: str
    width: float
    height: float
    char_boxes: tuple[PdfBox | None, ...]


def refine_pdf_citation_bboxes(document_bytes: bytes, payload: dict[str, Any]) -> dict[str, Any]:
    """Return payload with document citation bboxes refined from the PDF text layer."""
    try:
        pages = _load_pdf_text_pages(document_bytes)
    except Exception:
        return payload
    if not pages:
        return payload
    return refine_citation_bboxes_from_text_pages(payload, pages)


def refine_citation_bboxes_from_text_pages(
    payload: dict[str, Any],
    pages: list[TextPage],
) -> dict[str, Any]:
    refined = copy.deepcopy(payload)
    _refine_node(refined, pages)
    return refined


def _load_pdf_text_pages(document_bytes: bytes) -> list[TextPage]:
    import pypdfium2

    pdf = pypdfium2.PdfDocument(document_bytes)
    pages: list[TextPage] = []
    try:
        for page_index in range(len(pdf)):
            page = pdf[page_index]
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_range(0, textpage.count_chars())
                char_boxes: list[PdfBox | None] = []
                for char_index, char in enumerate(text):
                    if char.isspace():
                        char_boxes.append(None)
                        continue
                    try:
                        raw_box = textpage.get_charbox(char_index)
                    except Exception:
                        char_boxes.append(None)
                    else:
                        char_boxes.append(
                            (
                                float(raw_box[0]),
                                float(raw_box[1]),
                                float(raw_box[2]),
                                float(raw_box[3]),
                            )
                        )
                pages.append(
                    TextPage(
                        text=text,
                        width=float(page.get_width()),
                        height=float(page.get_height()),
                        char_boxes=tuple(char_boxes),
                    )
                )
            finally:
                textpage.close()
                page.close()
    finally:
        pdf.close()
    return pages


def _refine_node(node: object, pages: list[TextPage]) -> None:
    if isinstance(node, list):
        for item in node:
            _refine_node(item, pages)
        return
    if not isinstance(node, dict):
        return
    for key, value in list(node.items()):
        if _is_document_citation(value):
            node[key] = _refine_citation(value, parent=node, pages=pages)
        else:
            _refine_node(value, pages)


def _is_document_citation(value: object) -> bool:
    return (
        isinstance(value, dict)
        and value.get("source_type") == "document"
        and isinstance(value.get("source_id"), str)
        and isinstance(value.get("quote_or_value"), str)
    )


def _refine_citation(
    citation: dict[str, Any],
    *,
    parent: dict[str, Any],
    pages: list[TextPage],
) -> dict[str, Any]:
    page_index = _page_index(citation.get("page_or_section"))
    if page_index is None or page_index >= len(pages):
        return citation
    page = pages[page_index]
    fragments = _fragments(citation, parent)
    if not fragments:
        return citation

    anchor_boxes = _anchor_boxes(page, citation, parent)
    if not anchor_boxes:
        anchor_boxes = _find_fragment_boxes(page, fragments[0])
    if not anchor_boxes:
        return citation

    anchor = _union(anchor_boxes)
    anchor_center_y = (anchor[1] + anchor[3]) / 2
    boxes: list[NormBox] = []
    for fragment in fragments:
        for box in _find_fragment_boxes(page, fragment):
            center_y = (box[1] + box[3]) / 2
            if abs(center_y - anchor_center_y) <= 0.075:
                boxes.append(box)
    if not boxes:
        boxes = anchor_boxes

    refined = dict(citation)
    refined["bbox"] = list(_pad(_union(boxes)))
    return refined


def _page_index(value: object) -> int | None:
    try:
        page_number = int(str(value))
    except (TypeError, ValueError):
        return None
    if page_number < 1:
        return None
    return page_number - 1


def _anchor_boxes(
    page: TextPage,
    citation: dict[str, Any],
    parent: dict[str, Any],
) -> list[NormBox]:
    for key in ("test_name", "chief_concern", "name", "substance", "condition"):
        value = parent.get(key)
        if isinstance(value, str):
            for fragment in _expand_fragment(value):
                boxes = _find_fragment_boxes(page, fragment)
                if boxes:
                    return [_topmost(boxes)]
    quote = citation.get("quote_or_value")
    if isinstance(quote, str):
        for fragment in _expand_fragment(quote):
            boxes = _find_fragment_boxes(page, fragment)
            if boxes:
                return [_topmost(boxes)]
    return []


def _fragments(citation: dict[str, Any], parent: dict[str, Any]) -> list[str]:
    raw: list[str] = []
    for key in (
        "test_name",
        "chief_concern",
        "name",
        "substance",
        "condition",
        "reference_range",
        "reaction",
        "dose",
        "frequency",
    ):
        value = parent.get(key)
        if isinstance(value, str):
            raw.append(value)
    value = parent.get("value")
    if isinstance(value, int | float | str):
        raw.extend(_value_fragments(value))
    quote = citation.get("quote_or_value")
    if isinstance(quote, str):
        raw.append(quote)

    fragments: list[str] = []
    seen: set[str] = set()
    for item in raw:
        for fragment in _expand_fragment(item):
            key = _collapse_spaces(fragment).casefold()
            if key and key not in seen:
                seen.add(key)
                fragments.append(fragment)
    return fragments


def _value_fragments(value: int | float | str) -> list[str]:
    text = str(value).strip()
    fragments = [text]
    if isinstance(value, float) and value.is_integer():
        fragments.append(str(int(value)))
    return fragments


def _expand_fragment(value: str) -> list[str]:
    text = _collapse_spaces(value)
    candidates = [text]
    candidates.extend(_collapse_spaces(part) for part in _SPLIT_RE.split(text))
    if "," in text:
        candidates.extend(_collapse_spaces(part) for part in text.split(","))
    for match in re.finditer(r"\(([^)]+)\)", text):
        candidates.append(_collapse_spaces(match.group(1)))
    if "(" in text:
        candidates.append(_collapse_spaces(text.split("(", 1)[0]))
    return [candidate for candidate in candidates if _usable_fragment(candidate)]


def _usable_fragment(value: str) -> bool:
    return len(value) >= 3 and any(char.isalnum() for char in value)


def _find_fragment_boxes(page: TextPage, fragment: str) -> list[NormBox]:
    text, index_map = _searchable_text(page.text)
    needle, _ = _searchable_text(fragment)
    if not needle:
        return []
    boxes: list[NormBox] = []
    offset = 0
    while True:
        match_index = text.find(needle, offset)
        if match_index < 0:
            break
        offset = match_index + 1
        if not _has_boundaries(text, match_index, match_index + len(needle)):
            continue
        raw_start = index_map[match_index]
        raw_end = index_map[match_index + len(needle) - 1] + 1
        match_boxes = [
            _normalize_box(box, page)
            for box in page.char_boxes[raw_start:raw_end]
            if box is not None
        ]
        if match_boxes:
            boxes.append(_union(match_boxes))
    return boxes


def _has_boundaries(text: str, start: int, end: int) -> bool:
    if start > 0 and (text[start - 1].isalnum() or text[start - 1] == "-"):
        return False
    return not (end < len(text) and (text[end].isalnum() or text[end] == "-"))


def _searchable_text(value: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    index_map: list[int] = []
    previous_space = False
    for index, char in enumerate(value):
        if char.isspace():
            if not previous_space:
                chars.append(" ")
                index_map.append(index)
                previous_space = True
            continue
        chars.append(char.casefold())
        index_map.append(index)
        previous_space = False
    return "".join(chars), index_map


def _collapse_spaces(value: str) -> str:
    return " ".join(value.strip().split())


def _normalize_box(box: PdfBox, page: TextPage) -> NormBox:
    left, bottom, right, top = box
    return (
        max(0.0, min(1.0, left / page.width)),
        max(0.0, min(1.0, 1 - (top / page.height))),
        max(0.0, min(1.0, right / page.width)),
        max(0.0, min(1.0, 1 - (bottom / page.height))),
    )


def _union(boxes: list[NormBox]) -> NormBox:
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _topmost(boxes: list[NormBox]) -> NormBox:
    return min(boxes, key=lambda box: (box[1], box[0]))


def _pad(box: NormBox) -> NormBox:
    return (
        max(0.0, box[0] - 0.006),
        max(0.0, box[1] - 0.006),
        min(1.0, box[2] + 0.006),
        min(1.0, box[3] + 0.006),
    )
