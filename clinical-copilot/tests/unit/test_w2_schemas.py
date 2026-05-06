"""Week 2 extraction schema validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.citation import EvidenceCitation
from app.schemas.intake import IntakeForm
from app.schemas.lab import LabReport


def _doc_citation(field: str = "a1c") -> dict[str, object]:
    return {
        "source_type": "document",
        "source_id": "doc-1",
        "page_or_section": 1,
        "field_or_chunk_id": field,
        "claim": "A1C 8.7",
        "quote_or_value": "HbA1c 8.7 %",
        "bbox": (10.0, 20.0, 100.0, 40.0),
    }


def test_document_citation_requires_bbox() -> None:
    data = _doc_citation()
    data.pop("bbox")
    with pytest.raises(ValidationError, match="bbox is required"):
        EvidenceCitation.model_validate(data)


def test_lab_report_rejects_extra_fields() -> None:
    payload = {
        "patient_id": "patient-1",
        "document_reference_id": "doc-1",
        "results": [
            {
                "test_name": "Hemoglobin A1c",
                "value": 8.7,
                "unit": "%",
                "reference_range": "<7.0",
                "collection_date": "2026-04-28",
                "abnormal_flag": "H",
                "confidence": 0.91,
                "citation": _doc_citation(),
                "extra": "not allowed",
            }
        ],
    }
    with pytest.raises(ValidationError):
        LabReport.model_validate(payload)


def test_lab_report_normalizes_common_abnormal_flag_aliases() -> None:
    payload = {
        "patient_id": "patient-1",
        "document_reference_id": "doc-1",
        "results": [
            {
                "test_name": "LDL Cholesterol",
                "value": 158,
                "unit": "mg/dL",
                "reference_range": "<100",
                "collection_date": "2026-04-28",
                "abnormal_flag": "High",
                "confidence": 0.91,
                "citation": _doc_citation(),
            }
        ],
    }

    report = LabReport.model_validate(payload)

    assert report.results[0].abnormal_flag == "H"


def test_intake_form_accepts_required_fields() -> None:
    payload = {
        "patient_id": "patient-1",
        "document_reference_id": "doc-2",
        "demographics": {
            "name": "Maria Garcia",
            "date_of_birth": "1968-04-12",
            "sex": "female",
            "citation": _doc_citation("demographics"),
        },
        "chief_concern": "Follow-up for diabetes labs",
        "chief_concern_citation": _doc_citation("chief_concern"),
        "current_medications": [
            {
                "name": "metformin",
                "dose": "500 mg",
                "frequency": "twice daily",
                "citation": _doc_citation("medications[0]"),
            }
        ],
        "allergies": [
            {
                "substance": "Penicillin",
                "reaction": "Hives",
                "citation": _doc_citation("allergies[0]"),
            }
        ],
        "family_history": [
            {
                "relation": "mother",
                "condition": "type 2 diabetes",
                "citation": _doc_citation("family_history[0]"),
            }
        ],
    }
    form = IntakeForm.model_validate(payload)
    assert form.chief_concern == "Follow-up for diabetes labs"
    assert form.demographics.name == "Maria Garcia"


def test_intake_form_normalizes_common_sex_aliases() -> None:
    payload = {
        "patient_id": "patient-1",
        "document_reference_id": "doc-2",
        "demographics": {
            "name": "Maria Garcia",
            "date_of_birth": "1968-04-12",
            "sex": "F",
            "citation": _doc_citation("demographics"),
        },
        "chief_concern": "Follow-up for diabetes labs",
        "chief_concern_citation": _doc_citation("chief_concern"),
        "current_medications": [],
        "allergies": [],
        "family_history": [],
    }

    form = IntakeForm.model_validate(payload)

    assert form.demographics.sex == "female"
