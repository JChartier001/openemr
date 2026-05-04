"""Pydantic v2 schemas for Week 2 multimodal extraction (W2_ARCHITECTURE.md §4).

Public re-exports for convenience: callers import from `app.schemas` directly
rather than reaching into individual submodules.
"""

from __future__ import annotations

from app.schemas.citation import BBox, Citation, SourceType
from app.schemas.intake import (
    Allergy,
    Demographics,
    FamilyHistoryItem,
    IntakeForm,
    Medication,
    Sex,
)
from app.schemas.lab import AbnormalFlag, LabReport, LabResult
from app.schemas.response import ResponseEnvelope, Segment, SegmentKind

__all__ = [
    "AbnormalFlag",
    "Allergy",
    "BBox",
    "Citation",
    "Demographics",
    "FamilyHistoryItem",
    "IntakeForm",
    "LabReport",
    "LabResult",
    "Medication",
    "ResponseEnvelope",
    "Segment",
    "SegmentKind",
    "Sex",
    "SourceType",
]
