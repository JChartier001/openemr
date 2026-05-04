"""Unit tests for the response envelope schema (segments + citations)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.citation import Citation
from app.schemas.response import ResponseEnvelope, Segment


def _fhir_citation() -> Citation:
    return Citation(
        source_type="fhir",
        source_id="obs-1",
        field_or_chunk_id="valueQuantity.value",
        claim="A1C 8.4 in November",
        quote_or_value="8.4",
    )


def _guideline_citation() -> Citation:
    return Citation(
        source_type="guideline",
        source_id="ada-chunk-42",
        page_or_section="Section 2",
        field_or_chunk_id="chunk_42",
        claim="ADA: A1C ≥6.5% confirms diabetes diagnosis",
        quote_or_value="HbA1c ≥ 6.5% on two separate occasions confirms diabetes diagnosis",
    )


def test_agent_voice_segment_no_citation() -> None:
    s = Segment(kind="agent_voice", text="For your 2pm with Maria:")
    assert s.citation_id is None


def test_agent_voice_rejects_citation_id() -> None:
    with pytest.raises(ValidationError, match="citation_id must be null when kind='agent_voice'"):
        Segment(kind="agent_voice", text="Hello", citation_id=0)


def test_cited_quote_requires_citation_id() -> None:
    with pytest.raises(ValidationError, match="citation_id is required when kind='cited_quote'"):
        Segment(kind="cited_quote", text="some quote")


def test_cited_quote_with_citation_id() -> None:
    s = Segment(kind="cited_quote", text="A1C 8.4", citation_id=0)
    assert s.kind == "cited_quote"
    assert s.citation_id == 0


def test_segment_text_required() -> None:
    with pytest.raises(ValidationError):
        Segment(kind="agent_voice", text="")


def test_minimal_envelope_all_agent_voice() -> None:
    env = ResponseEnvelope(
        segments=[Segment(kind="agent_voice", text="No data available.")],
        citations=[],
    )
    assert len(env.segments) == 1
    assert env.citations == []


def test_envelope_with_mixed_segments() -> None:
    env = ResponseEnvelope(
        segments=[
            Segment(kind="agent_voice", text="Maria's prior A1C was "),
            Segment(kind="cited_quote", text="8.4", citation_id=0),
            Segment(kind="agent_voice", text=" in November. ADA states: "),
            Segment(kind="cited_quote",
                    text="HbA1c ≥ 6.5% on two separate occasions confirms diabetes diagnosis",
                    citation_id=1),
        ],
        citations=[_fhir_citation(), _guideline_citation()],
    )
    assert len(env.segments) == 4
    assert env.segments[1].citation_id == 0
    assert env.segments[3].citation_id == 1


def test_envelope_citation_id_out_of_range_rejected() -> None:
    with pytest.raises(ValidationError, match="out of range"):
        ResponseEnvelope(
            segments=[
                Segment(kind="agent_voice", text="Per the chart: "),
                Segment(kind="cited_quote", text="8.4", citation_id=5),
            ],
            citations=[_fhir_citation()],  # only index 0 is valid
        )


def test_envelope_citation_id_negative_rejected() -> None:
    with pytest.raises(ValidationError, match="out of range"):
        ResponseEnvelope(
            segments=[
                Segment(kind="cited_quote", text="x", citation_id=-1),
            ],
            citations=[_fhir_citation()],
        )


def test_envelope_requires_at_least_one_segment() -> None:
    with pytest.raises(ValidationError):
        ResponseEnvelope(segments=[], citations=[])


def test_envelope_subset_lists_default_empty() -> None:
    env = ResponseEnvelope(
        segments=[Segment(kind="agent_voice", text="Empty answer.")],
        citations=[],
    )
    assert env.extracted_facts == []
    assert env.evidence == []


def test_envelope_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        ResponseEnvelope(  # type: ignore[call-arg]
            segments=[Segment(kind="agent_voice", text="x")],
            citations=[],
            response="legacy field — should be rejected",
        )
