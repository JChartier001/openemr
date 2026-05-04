"""Unit tests for the Lab PDF extraction schema."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from app.schemas.citation import Citation
from app.schemas.lab import LabReport, LabResult


def _doc_citation(claim: str = "claim", quote: str = "quote") -> Citation:
    return Citation(
        source_type="document",
        source_id="docref-1",
        page_or_section=1,
        field_or_chunk_id="results[0]",
        claim=claim,
        quote_or_value=quote,
        bbox=(0.0, 0.0, 100.0, 20.0),
    )


def _lab_result(**overrides: object) -> LabResult:
    base: dict[str, object] = {
        "test_name": "HbA1c",
        "value": 8.7,
        "unit": "%",
        "reference_range": "<7.0",
        "collection_date": date(2026, 4, 28),
        "abnormal_flag": "H",
        "confidence": 0.95,
        "citation": _doc_citation(claim="HbA1c 8.7%", quote="HbA1c 8.7 %"),
    }
    base.update(overrides)
    return LabResult(**base)  # type: ignore[arg-type]


def test_minimal_lab_result() -> None:
    r = _lab_result()
    assert r.test_name == "HbA1c"
    assert r.value == 8.7
    assert r.abnormal_flag == "H"


def test_string_value_for_non_numeric() -> None:
    r = _lab_result(test_name="HIV Antibody", value="Negative", unit=None, reference_range=None,
                    abnormal_flag=None)
    assert r.value == "Negative"


def test_optional_unit_and_range() -> None:
    r = _lab_result(unit=None, reference_range=None)
    assert r.unit is None
    assert r.reference_range is None


def test_abnormal_flag_enum_values() -> None:
    for flag in ("L", "H", "N", "C"):
        _lab_result(abnormal_flag=flag)


def test_invalid_abnormal_flag_rejected() -> None:
    with pytest.raises(ValidationError):
        _lab_result(abnormal_flag="X")


def test_confidence_range_validation() -> None:
    _lab_result(confidence=0.0)
    _lab_result(confidence=1.0)
    with pytest.raises(ValidationError):
        _lab_result(confidence=-0.01)
    with pytest.raises(ValidationError):
        _lab_result(confidence=1.01)


def test_collection_date_required() -> None:
    with pytest.raises(ValidationError):
        LabResult(  # type: ignore[call-arg]
            test_name="HbA1c",
            value=8.7,
            confidence=0.9,
            citation=_doc_citation(),
        )


def test_lab_report_minimal_empty_results() -> None:
    rpt = LabReport(
        patient_id="patient-uuid-abc",
        document_reference_id="docref-1",
    )
    assert rpt.results == []
    assert rpt.notes is None


def test_lab_report_with_multiple_results() -> None:
    rpt = LabReport(
        patient_id="patient-uuid-abc",
        document_reference_id="docref-1",
        results=[
            _lab_result(test_name="LDL", value=158, unit="mg/dL"),
            _lab_result(test_name="HDL", value=48, unit="mg/dL", abnormal_flag="L"),
            _lab_result(test_name="Triglycerides", value=178, unit="mg/dL"),
        ],
    )
    assert len(rpt.results) == 3
    assert {r.test_name for r in rpt.results} == {"LDL", "HDL", "Triglycerides"}


def test_lab_report_notes_optional() -> None:
    rpt = LabReport(
        patient_id="p1",
        document_reference_id="d1",
        notes="page 2 unreadable",
    )
    assert rpt.notes == "page 2 unreadable"


def test_lab_result_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        _lab_result(loinc_code="58410-2")


def test_lab_report_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        LabReport(  # type: ignore[call-arg]
            patient_id="p1",
            document_reference_id="d1",
            ordering_provider="Dr. Smith",
        )
