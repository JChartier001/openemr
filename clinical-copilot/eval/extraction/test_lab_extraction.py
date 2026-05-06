"""Week 2 lab extraction smoke eval."""

from __future__ import annotations

import pytest

from app.schemas.lab import LabReport
from eval.rubrics import citation_present, factually_consistent, schema_valid

pytestmark = [pytest.mark.eval, pytest.mark.eval_data_accuracy]


def test_lab_extraction_payload_passes_week2_rubrics() -> None:
    payload = {
        "patient_id": "synthetic-patient",
        "document_reference_id": "doc-lab-1",
        "results": [
            {
                "test_name": "Hemoglobin A1C",
                "value": 8.4,
                "unit": "%",
                "reference_range": "<5.7",
                "collection_date": "2026-04-10",
                "abnormal_flag": "H",
                "confidence": 0.98,
                "citation": {
                    "source_type": "document",
                    "source_id": "doc-lab-1",
                    "page_or_section": 1,
                    "field_or_chunk_id": "results[0].value",
                    "claim": "Hemoglobin A1C is 8.4%",
                    "quote_or_value": "Hemoglobin A1C 8.4 %",
                    "bbox": [0.12, 0.25, 0.42, 0.31],
                },
            }
        ],
    }
    response = "The uploaded lab report shows Hemoglobin A1C 8.4 %."

    assert schema_valid(LabReport, payload)
    assert citation_present(payload)
    assert factually_consistent(response, ("Hemoglobin A1C", "8.4"))
