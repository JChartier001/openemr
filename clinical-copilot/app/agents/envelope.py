"""Structured citation envelope (BUILD_PLAN.md §E.4).

Verification operates on the citations array, not the free-text response.
The LLM is instructed to emit this envelope shape; structured-output mode
enforces it. Anything in `response` whose underlying claim isn't covered by
a citation is treated as unverified.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

BBox = tuple[float, float, float, float]


class Citation(BaseModel):
    """A single factual claim traced back to a specific FHIR field."""

    claim: str = Field(
        description=("The factual claim being supported, e.g. 'A1C is 8.4 (Jan 15, 2026)'.")
    )
    resource_type: str = Field(
        description="FHIR resource type the claim came from, e.g. 'Observation'."
    )
    resource_id: str = Field(description="FHIR resource id, e.g. 'obs-1234'.")
    field: str = Field(
        description=(
            "JSON path inside the resource that produced the value, e.g. "
            "'valueQuantity.value' or 'medicationCodeableConcept.coding[0].display'."
        )
    )
    value: str = Field(description="The literal value as it appears in the FHIR resource.")
    page: int | str | None = Field(
        default=None,
        description="Document page or guideline section when the source is not a FHIR field.",
    )
    bbox: BBox | None = Field(
        default=None,
        description="Normalized document bbox [x1, y1, x2, y2] for click-to-source overlays.",
    )


class CitationEnvelope(BaseModel):
    """Strict response envelope from the LLM."""

    response: str = Field(description="The free-text answer the physician sees.")
    citations: list[Citation] = Field(
        default_factory=list,
        description="One entry per factual claim in `response`.",
    )
