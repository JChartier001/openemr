"""Strict lab-report extraction schema."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .citation import EvidenceCitation


class LabResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_name: str
    value: float | str
    unit: str | None = None
    reference_range: str | None = None
    collection_date: date
    abnormal_flag: Literal["L", "H", "N", "C"] | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    citation: EvidenceCitation

    @field_validator("abnormal_flag", mode="before")
    @classmethod
    def normalize_abnormal_flag(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip().upper()
        if not text:
            return None
        aliases = {
            "LOW": "L",
            "LO": "L",
            "L": "L",
            "HIGH": "H",
            "HI": "H",
            "H": "H",
            "NORMAL": "N",
            "NEGATIVE": "N",
            "N": "N",
            "CRITICAL": "C",
            "CRIT": "C",
            "PANIC": "C",
            "C": "C",
        }
        return aliases.get(text, text)


class LabReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: str
    document_reference_id: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    results: list[LabResult]
    notes: str | None = None
