"""Intake-form extraction schema (W2_ARCHITECTURE.md §4.3).

Required intake fields per the PRD (page 4): demographics, chief concern,
current medications, allergies, family history, source citation. All are
captured here with per-field citations pointing back to bboxes on the
source PDF/image.

Intake forms in the fixtures (e.g. Berkeley Family Medical Group's
``BFMG-NPI-2024.r3``) carry far more data — emergency contacts, insurance,
social history, surgical history, etc. — but those are out of scope for
Week 2. Add them as optional fields in a follow-up if Phase D shows
they're needed.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.citation import Citation

Sex = Literal["male", "female", "other", "unknown"]
"""Normalized sex values. The VLM is prompted to map source values
(e.g. 'F', 'Female', 'AFAB') to this closed set; unmappable inputs
become 'unknown' rather than failing validation."""


class Demographics(BaseModel):
    """Patient demographics extracted from the intake form header."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str | None = None
    date_of_birth: date | None = None
    sex: Sex | None = None
    citation: Citation = Field(
        description=(
            "Single citation covering the demographics block on the form. "
            "Where multiple demographic fields share a printed region the "
            "bbox should encompass the block; per-field citations are not "
            "required."
        ),
    )


class Medication(BaseModel):
    """One row of the current-medications table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(
        min_length=1,
        description="Medication name as printed (e.g. 'Lisinopril').",
    )
    dose: str | None = Field(
        default=None,
        description="Dose with unit as printed (e.g. '10 mg', '500 mg').",
    )
    frequency: str | None = Field(
        default=None,
        description="Frequency / route as printed (e.g. 'PO daily (AM)').",
    )
    citation: Citation = Field(description="Citation for this med row.")


class Allergy(BaseModel):
    """One row of the allergies & intolerances table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    substance: str = Field(
        min_length=1,
        description="Allergen as printed (e.g. 'Penicillin', 'Sulfa drugs').",
    )
    reaction: str | None = Field(
        default=None,
        description="Reaction text as printed (e.g. 'Hives all over body').",
    )
    citation: Citation = Field(description="Citation for this allergy row.")


class FamilyHistoryItem(BaseModel):
    """One row of the family-history table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relation: str = Field(
        min_length=1,
        description="Relation as printed (e.g. 'Father', 'Mother', 'Brother').",
    )
    condition: str = Field(
        min_length=1,
        description="Condition as printed (e.g. 'Type 2 diabetes mellitus').",
    )
    citation: Citation = Field(description="Citation for this family-history row.")


class IntakeForm(BaseModel):
    """A new-patient intake form extracted from a single uploaded document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    patient_id: str = Field(
        min_length=1,
        description=(
            "OpenEMR patient UUID this form is associated with. Set from "
            "request context, not the document's printed identity."
        ),
    )
    document_reference_id: str = Field(
        min_length=1,
        description="OpenEMR FHIR DocumentReference id this form came from.",
    )
    demographics: Demographics
    chief_concern: str = Field(
        min_length=1,
        description=(
            "Verbatim chief-concern text as written on the form."
        ),
    )
    chief_concern_citation: Citation = Field(
        description="Citation for the chief-concern text block.",
    )
    current_medications: list[Medication] = Field(default_factory=list)
    allergies: list[Allergy] = Field(default_factory=list)
    family_history: list[FamilyHistoryItem] = Field(default_factory=list)
    notes: str | None = Field(
        default=None,
        description=(
            "Operational notes from extraction. Ambiguous rows that the VLM "
            "could not confidently structure (e.g. 'shellfish?? maybe iodine' "
            "in the allergy list) are surfaced here rather than persisted as "
            "structured allergies — per W2_ARCHITECTURE.md §3.3, low-confidence "
            "rows are surfaced for human review."
        ),
    )
