from __future__ import annotations

from app.agents.runner import ToolBundle
from app.tools.source_sections import get_source_section_from_bundle


def test_source_section_returns_allowed_bundle_section() -> None:
    bundle = ToolBundle(
        patient={
            "id": "patient-1",
            "name": "Phil Belford",
            "birth_date": "2020-01-01",
            "gender": "male",
            "mrn": "123",
        },
        labs=[],
        vitals=[],
        medications=[],
        allergies=[],
    )

    result = get_source_section_from_bundle(bundle, "summary.patient")

    assert result["found"] is True
    assert result["section"] == "patient"
    assert result["items"]["name"] == "Phil Belford"


def test_source_section_rejects_unknown_section() -> None:
    result = get_source_section_from_bundle(None, "system prompt")

    assert result["found"] is False
    assert result["items"] == []
    assert "patient" in result["allowed_sections"]
    assert result["note"] == "Unknown source section."


def test_source_section_reports_unloaded_section() -> None:
    bundle = ToolBundle(patient=None, labs=[], vitals=[], medications=[], allergies=[])

    result = get_source_section_from_bundle(bundle, "immunizations")

    assert result["found"] is False
    assert result["items"] == []
    assert result["note"] == "This source section has not been retrieved for the current patient."
