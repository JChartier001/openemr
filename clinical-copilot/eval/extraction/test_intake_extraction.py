"""Week 2 intake extraction smoke eval."""

from __future__ import annotations

import pytest

from app.schemas.intake import IntakeForm
from eval.rubrics import citation_present, factually_consistent, schema_valid

pytestmark = [pytest.mark.eval, pytest.mark.eval_data_accuracy]


def _citation(field: str, quote: str) -> dict[str, object]:
    return {
        "source_type": "document",
        "source_id": "doc-intake-1",
        "page_or_section": 1,
        "field_or_chunk_id": field,
        "claim": field,
        "quote_or_value": quote,
        "bbox": [0.1, 0.1, 0.5, 0.2],
    }


def test_intake_extraction_payload_passes_week2_rubrics() -> None:
    payload = {
        "patient_id": "synthetic-patient",
        "document_reference_id": "doc-intake-1",
        "demographics": {
            "name": "Synthetic Patient",
            "date_of_birth": "1970-01-02",
            "sex": "female",
            "citation": _citation("demographics", "Synthetic Patient 01/02/1970 female"),
        },
        "chief_concern": "New patient diabetes follow-up",
        "chief_concern_citation": _citation(
            "chief_concern",
            "New patient diabetes follow-up",
        ),
        "current_medications": [
            {
                "name": "metformin",
                "dose": "500 mg",
                "frequency": "twice daily",
                "citation": _citation(
                    "current_medications[0]",
                    "metformin 500 mg twice daily",
                ),
            }
        ],
        "allergies": [
            {
                "substance": "penicillin",
                "reaction": "hives",
                "citation": _citation("allergies[0]", "penicillin - hives"),
            }
        ],
        "family_history": [
            {
                "relation": "mother",
                "condition": "diabetes",
                "citation": _citation("family_history[0]", "mother diabetes"),
            }
        ],
    }
    response = "The intake form lists metformin and a penicillin allergy."

    assert schema_valid(IntakeForm, payload)
    assert citation_present(payload)
    assert factually_consistent(response, ("metformin", "penicillin"))
