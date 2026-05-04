"""Unit tests for the intake-form extraction schema."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from app.schemas.citation import Citation
from app.schemas.intake import (
    Allergy,
    Demographics,
    FamilyHistoryItem,
    IntakeForm,
    Medication,
)


def _doc_citation(field_id: str = "demographics", claim: str = "claim") -> Citation:
    return Citation(
        source_type="document",
        source_id="docref-intake-1",
        page_or_section=1,
        field_or_chunk_id=field_id,
        claim=claim,
        quote_or_value="some verbatim text",
        bbox=(0.0, 0.0, 100.0, 20.0),
    )


def _demographics(**overrides: object) -> Demographics:
    base: dict[str, object] = {
        "name": "Margaret Chen",
        "date_of_birth": date(1967, 8, 14),
        "sex": "female",
        "citation": _doc_citation("demographics", "Margaret Chen, DOB 1967-08-14"),
    }
    base.update(overrides)
    return Demographics(**base)  # type: ignore[arg-type]


def test_demographics_minimal_all_optional_null() -> None:
    d = Demographics(citation=_doc_citation())
    assert d.name is None
    assert d.date_of_birth is None
    assert d.sex is None


def test_demographics_full() -> None:
    d = _demographics()
    assert d.name == "Margaret Chen"
    assert d.sex == "female"


def test_sex_enum_values() -> None:
    for sex in ("male", "female", "other", "unknown"):
        _demographics(sex=sex)


def test_invalid_sex_rejected() -> None:
    with pytest.raises(ValidationError):
        _demographics(sex="Female")  # capital — must be normalized by VLM


def test_medication_required_name() -> None:
    m = Medication(name="Lisinopril", dose="10 mg", frequency="PO daily",
                   citation=_doc_citation("meds[0]"))
    assert m.name == "Lisinopril"
    with pytest.raises(ValidationError):
        Medication(name="", dose="10 mg", frequency="PO daily",
                   citation=_doc_citation("meds[0]"))


def test_medication_optional_dose_frequency() -> None:
    m = Medication(name="Aspirin", citation=_doc_citation("meds[3]"))
    assert m.dose is None
    assert m.frequency is None


def test_allergy_required_substance() -> None:
    a = Allergy(substance="Penicillin", reaction="Hives",
                citation=_doc_citation("allergies[0]"))
    assert a.substance == "Penicillin"
    assert a.reaction == "Hives"


def test_allergy_optional_reaction() -> None:
    a = Allergy(substance="Sulfa drugs", citation=_doc_citation("allergies[1]"))
    assert a.reaction is None


def test_family_history_item() -> None:
    f = FamilyHistoryItem(relation="Father", condition="Myocardial infarction",
                          citation=_doc_citation("family[0]"))
    assert f.relation == "Father"
    assert f.condition == "Myocardial infarction"


def test_family_history_requires_relation_and_condition() -> None:
    with pytest.raises(ValidationError):
        FamilyHistoryItem(relation="", condition="HTN", citation=_doc_citation())
    with pytest.raises(ValidationError):
        FamilyHistoryItem(relation="Mother", condition="", citation=_doc_citation())


def test_intake_form_minimal() -> None:
    form = IntakeForm(
        patient_id="patient-uuid-abc",
        document_reference_id="docref-intake-1",
        demographics=_demographics(),
        chief_concern="Tired and short of breath",
        chief_concern_citation=_doc_citation("chief_concern", "Tired and short of breath"),
    )
    assert form.current_medications == []
    assert form.allergies == []
    assert form.family_history == []
    assert form.notes is None


def test_intake_form_fully_populated() -> None:
    form = IntakeForm(
        patient_id="patient-uuid-abc",
        document_reference_id="docref-intake-1",
        demographics=_demographics(),
        chief_concern="Tired during the day, mild chest tightness when walking uphill",
        chief_concern_citation=_doc_citation("chief_concern"),
        current_medications=[
            Medication(name="Lisinopril", dose="10 mg", frequency="PO daily",
                       citation=_doc_citation("meds[0]")),
            Medication(name="Metformin", dose="500 mg", frequency="PO twice daily",
                       citation=_doc_citation("meds[1]")),
        ],
        allergies=[
            Allergy(substance="Penicillin", reaction="Hives",
                    citation=_doc_citation("allergies[0]")),
        ],
        family_history=[
            FamilyHistoryItem(relation="Father", condition="Myocardial infarction",
                              citation=_doc_citation("family[0]")),
            FamilyHistoryItem(relation="Mother", condition="Type 2 diabetes mellitus",
                              citation=_doc_citation("family[1]")),
        ],
        notes="Allergy 'shellfish?? maybe iodine' surfaced for clinician review",
    )
    assert len(form.current_medications) == 2
    assert len(form.family_history) == 2
    assert form.notes is not None


def test_intake_form_chief_concern_required() -> None:
    with pytest.raises(ValidationError):
        IntakeForm(
            patient_id="p1",
            document_reference_id="d1",
            demographics=_demographics(),
            chief_concern="",
            chief_concern_citation=_doc_citation(),
        )


def test_intake_form_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        IntakeForm(  # type: ignore[call-arg]
            patient_id="p1",
            document_reference_id="d1",
            demographics=_demographics(),
            chief_concern="Tired",
            chief_concern_citation=_doc_citation(),
            insurance_carrier="BCBS",  # not in schema
        )
