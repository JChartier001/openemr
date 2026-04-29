"""Unit tests for the CitationEnvelope schema."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.envelope import Citation, CitationEnvelope


def test_minimal_envelope_no_citations() -> None:
    env = CitationEnvelope(response="Hello", citations=[])
    assert env.response == "Hello"
    assert env.citations == []


def test_envelope_with_citations() -> None:
    env = CitationEnvelope(
        response="A1C is 8.4 (Jan 15, 2026).",
        citations=[
            Citation(
                claim="A1C is 8.4",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="8.4",
            )
        ],
    )
    assert len(env.citations) == 1
    assert env.citations[0].resource_id == "obs-1"


def test_citation_requires_all_fields() -> None:
    with pytest.raises(ValidationError):
        Citation(
            claim="x",
            resource_type="Observation",
            resource_id="obs-1",
            field="valueQuantity.value",
            # value missing
        )  # type: ignore[call-arg]
