"""Response envelope shape (W2_ARCHITECTURE.md §7).

The agent's final answer is structured, not free prose. A `ResponseEnvelope`
carries an ordered list of `Segment` objects — alternating between the
agent's own voice (bound by the clinical-boundary rule, no recommendation
language) and verbatim cited quotes from sources (where recommendation
language IS allowed because it's attributed).

This shape is what the verifier (`app.guardrails.verify_middleware`) reads:
agent-voice spans are scanned for forbidden interpretive language;
cited-quote spans are checked for verbatim agreement with their referenced
source's `quote_or_value`. The structure is what makes the rule mechanically
enforceable.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.citation import Citation

SegmentKind = Literal["agent_voice", "cited_quote"]
"""Kind of response span.

- ``agent_voice``: the agent's own words. Bound by the clinical-boundary
  rule (no recommendation/diagnosis/interpretation language).
- ``cited_quote``: verbatim text from a cited source (FHIR resource value,
  document quote, or guideline chunk text). Recommendation language IS
  allowed here because it's attributed to the source, not asserted by
  the agent.
"""


class Segment(BaseModel):
    """One contiguous span of the rendered response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: SegmentKind
    text: str = Field(
        min_length=1,
        description="The span's text exactly as it should appear to the user.",
    )
    citation_id: int | None = Field(
        default=None,
        description=(
            "Index into ResponseEnvelope.citations. Required when "
            "kind='cited_quote'; must be null when kind='agent_voice'."
        ),
    )

    @model_validator(mode="after")
    def _citation_id_consistency(self) -> Segment:
        if self.kind == "cited_quote" and self.citation_id is None:
            raise ValueError("citation_id is required when kind='cited_quote'")
        if self.kind == "agent_voice" and self.citation_id is not None:
            raise ValueError("citation_id must be null when kind='agent_voice'")
        return self


class ResponseEnvelope(BaseModel):
    """Strict response envelope from the LLM.

    The verifier consumes this directly — it does not parse the rendered
    response prose. Every clinical claim must have a corresponding entry
    in ``citations``; cited-quote segments must reference a valid index.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    segments: list[Segment] = Field(
        min_length=1,
        description="Ordered list of response spans. Concatenated for display.",
    )
    citations: list[Citation] = Field(
        default_factory=list,
        description=(
            "All sources referenced by cited-quote segments, indexed by "
            "position. Also serves as the verifier's source-existence check "
            "input."
        ),
    )
    extracted_facts: list[Citation] = Field(
        default_factory=list,
        description=(
            "Facts derived from uploaded documents that the response refers "
            "to. Subset of citations with source_type='document'."
        ),
    )
    evidence: list[Citation] = Field(
        default_factory=list,
        description=(
            "Guideline chunks that informed the response. Subset of "
            "citations with source_type='guideline'."
        ),
    )

    @model_validator(mode="after")
    def _citation_ids_in_range(self) -> ResponseEnvelope:
        max_index = len(self.citations) - 1
        for i, seg in enumerate(self.segments):
            if seg.citation_id is None:
                continue
            if seg.citation_id < 0 or seg.citation_id > max_index:
                raise ValueError(
                    f"segments[{i}].citation_id={seg.citation_id} is out of "
                    f"range for citations of length {len(self.citations)}"
                )
        return self
