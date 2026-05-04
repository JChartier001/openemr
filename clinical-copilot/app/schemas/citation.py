"""Citation model — every clinical claim traces back to one source via this shape.

Generalizes Week 1's `app.agents.envelope.Citation` (FHIR-only) to cover three
source kinds: chart resources (FHIR), document extractions, and guideline
retrievals. The verifier (`app.guardrails.verify_middleware`) enforces source
existence and factual consistency mechanically against the structured fields
here, not the response prose.

See `W2_ARCHITECTURE.md` §4.1 for the contract.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SourceType = Literal["fhir", "document", "guideline"]
"""Closed set of citation source kinds.

- ``fhir``: a FHIR resource retrieved from OpenEMR during this request.
- ``document``: an uploaded PDF/image processed by the intake-extractor.
  bbox is required.
- ``guideline``: a clinical-guideline chunk returned by the evidence-retriever.
"""

# (x0, y0, x1, y1) in PDF user-space units (1/72 inch), origin top-left.
# Resolution-independent so OCR validation and the click-to-source overlay use
# the same coordinates regardless of render zoom.
BBox = tuple[float, float, float, float]


class Citation(BaseModel):
    """A single factual claim traced back to a specific source field/region."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_type: SourceType = Field(
        description=(
            "One of 'fhir' (chart resource), 'document' (uploaded PDF/image "
            "extraction), or 'guideline' (RAG chunk)."
        ),
    )
    source_id: str = Field(
        min_length=1,
        description=(
            "FHIR resource id, DocumentReference id, or guideline chunk id."
        ),
    )
    page_or_section: int | str | None = Field(
        default=None,
        description=(
            "Page number for documents; section name for guidelines; null for FHIR."
        ),
    )
    field_or_chunk_id: str = Field(
        min_length=1,
        description=(
            "Path within the source — e.g. 'valueQuantity.value' for FHIR, "
            "'results[0].value' for a lab extraction, 'chunk_42' for a guideline."
        ),
    )
    claim: str = Field(
        min_length=1,
        description=(
            "Natural-language assertion this citation supports, e.g. "
            "'A1C 8.7% on April 28'. Retained from Week 1."
        ),
    )
    quote_or_value: str = Field(
        min_length=1,
        description=(
            "Verbatim text or value from the source. The verifier's "
            "factual-consistency check requires every number and date in "
            "`claim` to appear here."
        ),
    )
    bbox: BBox | None = Field(
        default=None,
        description=(
            "(x0, y0, x1, y1) in PDF user-space units (1/72 inch, top-left "
            "origin). REQUIRED when source_type='document'; must be null "
            "otherwise."
        ),
    )

    @model_validator(mode="after")
    def _bbox_consistency(self) -> Citation:
        if self.source_type == "document" and self.bbox is None:
            raise ValueError("bbox is required when source_type='document'")
        if self.source_type != "document" and self.bbox is not None:
            raise ValueError(
                f"bbox must be null when source_type='{self.source_type}'"
            )
        return self
