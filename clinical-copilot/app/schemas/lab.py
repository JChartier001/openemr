"""Lab PDF extraction schema (W2_ARCHITECTURE.md §4.2).

Every `LabResult` carries a `Citation` that points back to a specific bbox
on the source PDF. The VLM cannot return a result without bbox + verbatim
quote (enforced by `Citation`'s validator); the OCR cross-check (Phase D)
then verifies the quote actually appears at the claimed bbox.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.citation import Citation

AbnormalFlag = Literal["L", "H", "N", "C"]
"""Lab-result flag values: Low, High, Normal, Critical."""


class LabResult(BaseModel):
    """One row of a lab report — a single test, its value, and its citation.

    Reference ranges are stored as free-form text because real lab reports
    use multi-part ranges (e.g. ``"Optimal <100 / Borderline 130-159 / High
    160-189"``). Parsing a structured min/max is a Phase D extension.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    test_name: str = Field(
        min_length=1,
        description="Test name as printed (e.g. 'HbA1c', 'LDL Cholesterol').",
    )
    value: float | str = Field(
        description=(
            "Numeric result; or a string for non-numeric results "
            "(e.g. 'Negative', 'Detected')."
        ),
    )
    unit: str | None = Field(
        default=None,
        description="Reporting unit (e.g. 'mg/dL', '%'). Null for unitless results.",
    )
    reference_range: str | None = Field(
        default=None,
        description="Reference range as printed; free-form text.",
    )
    collection_date: date = Field(
        description="Specimen collection date (not report date).",
    )
    abnormal_flag: AbnormalFlag | None = Field(
        default=None,
        description="L=Low, H=High, N=Normal, C=Critical. Null when unflagged.",
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="VLM-reported per-field confidence (0.0 to 1.0).",
    )
    citation: Citation = Field(
        description=(
            "Source citation. Must have source_type='document' (validated "
            "elsewhere — see W2_ARCHITECTURE.md §3.7 OCR cross-check)."
        ),
    )


class LabReport(BaseModel):
    """A lab report extracted from a single uploaded document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    patient_id: str = Field(
        min_length=1,
        description=(
            "OpenEMR patient UUID this report is associated with. The "
            "intake-extractor sets this from the request context, not from "
            "the document content (the document's printed name is "
            "untrustworthy and may not match the chart)."
        ),
    )
    document_reference_id: str = Field(
        min_length=1,
        description="OpenEMR FHIR DocumentReference id this report came from.",
    )
    results: list[LabResult] = Field(
        default_factory=list,
        description=(
            "Validated lab rows. Empty list is valid (e.g. unreadable scan); "
            "see `notes` for diagnostic info."
        ),
    )
    notes: str | None = Field(
        default=None,
        description=(
            "Operational notes from extraction, e.g. 'page 2 unreadable' or "
            "'low-confidence fields dropped'. Not for clinical content."
        ),
    )
