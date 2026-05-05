"""Patient-scoped source-section lookup for already retrieved chart data."""

from __future__ import annotations

from typing import Any, TypedDict


class SourceSection(TypedDict):
    """A single source section from the active patient's retrieved bundle."""

    section: str
    found: bool
    items: Any
    allowed_sections: list[str]
    note: str | None


_SECTION_ATTRS: dict[str, str] = {
    "patient": "patient",
    "labs": "labs",
    "vitals": "vitals",
    "medications": "medications",
    "allergies": "allergies",
    "immunizations": "immunizations",
    "recent_orders": "recent_orders",
    "pending_results": "pending_results",
    "recent_documents": "recent_documents",
    "encounter_sources": "encounter_sources",
}

ALLOWED_SOURCE_SECTIONS: list[str] = list(_SECTION_ATTRS)


def get_source_section_from_bundle(bundle: Any | None, section: str) -> SourceSection:
    """Return a named section from an already authorized chart bundle.

    This intentionally does not query OpenEMR or FHIR. The caller can only
    inspect data that earlier tools already retrieved for the active patient.
    """
    normalized = _normalize_section(section)
    if normalized not in _SECTION_ATTRS:
        return {
            "section": normalized,
            "found": False,
            "items": [],
            "allowed_sections": ALLOWED_SOURCE_SECTIONS,
            "note": "Unknown source section.",
        }

    if bundle is None:
        return {
            "section": normalized,
            "found": False,
            "items": [],
            "allowed_sections": ALLOWED_SOURCE_SECTIONS,
            "note": "No chart source bundle is loaded for this session yet.",
        }

    value = getattr(bundle, _SECTION_ATTRS[normalized], None)
    if value is None:
        return {
            "section": normalized,
            "found": False,
            "items": [],
            "allowed_sections": ALLOWED_SOURCE_SECTIONS,
            "note": "This source section has not been retrieved for the current patient.",
        }

    return {
        "section": normalized,
        "found": True,
        "items": value,
        "allowed_sections": ALLOWED_SOURCE_SECTIONS,
        "note": None,
    }


def _normalize_section(section: str) -> str:
    normalized = section.strip().lower().replace("summary.", "")
    normalized = normalized.replace("-", "_").replace(" ", "_")
    return normalized
