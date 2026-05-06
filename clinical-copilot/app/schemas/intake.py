"""Strict intake-form extraction schema."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .citation import EvidenceCitation


class Demographics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    date_of_birth: date | None = None
    sex: Literal["male", "female", "other", "unknown"] | None = None
    citation: EvidenceCitation

    @field_validator("sex", mode="before")
    @classmethod
    def normalize_sex(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip().lower()
        if not text:
            return None
        aliases = {
            "m": "male",
            "man": "male",
            "male": "male",
            "f": "female",
            "woman": "female",
            "female": "female",
            "nonbinary": "other",
            "non-binary": "other",
            "other": "other",
            "unknown": "unknown",
            "unk": "unknown",
        }
        return aliases.get(text, text)


class Medication(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    dose: str | None = None
    frequency: str | None = None
    citation: EvidenceCitation


class Allergy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    substance: str
    reaction: str | None = None
    citation: EvidenceCitation


class FamilyHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relation: str
    condition: str
    citation: EvidenceCitation


class IntakeForm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: str
    document_reference_id: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    demographics: Demographics
    chief_concern: str
    chief_concern_citation: EvidenceCitation
    current_medications: list[Medication]
    allergies: list[Allergy]
    family_history: list[FamilyHistoryItem]
