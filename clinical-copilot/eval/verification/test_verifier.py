"""W2 verifier eval cases (Phase F5).

Realistic ResponseEnvelope shapes through ``verify_w2``; rubric
outcomes recorded on the ``rubrics`` fixture from ``eval/conftest.py``.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from app.audit.models import VerificationStatus
from app.guardrails.sources import (
    ExtractedDocumentSource,
    FHIRResourceRef,
    SourceContext,
)
from app.guardrails.verify_w2 import verify_w2
from app.schemas.citation import Citation
from app.schemas.response import ResponseEnvelope, Segment
from eval.rubrics import RubricRecord

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
OTHER_PATIENT = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")


def _ctx(
    *,
    fhir: list[FHIRResourceRef] | None = None,
    docs: list[ExtractedDocumentSource] | None = None,
    guidelines: set[str] | None = None,
) -> SourceContext:
    return SourceContext(
        fhir_resources=frozenset(fhir or []),
        active_patient_uuid=PATIENT,
        extracted_documents=tuple(docs or []),
        retrieved_guideline_chunks=frozenset(guidelines or set()),
    )


# -- Verifier eval cases ----------------------------------------------------


@pytest.mark.asyncio
async def test_envelope_with_all_three_source_types_passes(
    rubrics: RubricRecord,
) -> None:
    """The Maria scenario: response cites a FHIR observation, a document
    extraction, and a guideline chunk. All sources are in context;
    factual consistency holds; agent voice is clean."""
    fhir_cite = Citation(
        source_type="fhir",
        source_id="obs-nov-a1c",
        field_or_chunk_id="valueQuantity.value",
        claim="Prior A1C 8.4 in November",
        quote_or_value="8.4 %",
    )
    # NOTE: keep the claim text confined to numerics that are actually
    # in quote_or_value. The collection date is a separate document field
    # and would need its own citation; a date in the claim that isn't in
    # the cited row is exactly what the factual-consistency check is
    # designed to catch.
    doc_cite = Citation(
        source_type="document",
        source_id="docref-chen-lipid",
        page_or_section=1,
        field_or_chunk_id="results[0]",
        claim="HbA1c 8.7",
        quote_or_value="HbA1c    8.7 %    H    (<7.0)",
        bbox=[100.0, 100.0, 300.0, 130.0],
    )
    guideline_cite = Citation(
        source_type="guideline",
        source_id="ada-2025-glycemic-targets-a1c-goal",
        page_or_section="Glycemic Targets",
        field_or_chunk_id="para_1",
        claim="ADA recommends A1C goal of <7%",
        quote_or_value="A1C goal of less than 7% is reasonable",
    )
    env = ResponseEnvelope(
        segments=[
            Segment(kind="agent_voice", text="Today's lab shows "),
            Segment(kind="cited_quote", text="HbA1c    8.7 %", citation_id=1),
            Segment(kind="agent_voice", text=" up from "),
            Segment(kind="cited_quote", text="8.4", citation_id=0),
            Segment(kind="agent_voice", text=" in November. ADA: "),
            Segment(
                kind="cited_quote",
                text="A1C goal of less than 7% is reasonable",
                citation_id=2,
            ),
        ],
        citations=[fhir_cite, doc_cite, guideline_cite],
    )
    ctx = _ctx(
        fhir=[FHIRResourceRef("Observation", "obs-nov-a1c", PATIENT)],
        docs=[
            ExtractedDocumentSource(
                document_reference_id="docref-chen-lipid",
                available_field_ids=frozenset({"results[0]"}),
            )
        ],
        guidelines={"ada-2025-glycemic-targets-a1c-goal"},
    )
    result = verify_w2(env, ctx)

    rubrics.passed("schema_valid", note="ResponseEnvelope passes Pydantic")
    if result.status == VerificationStatus.VERIFIED:
        rubrics.passed(
            "factually_consistent",
            note="all 3 source types verified; numerics + dates consistent",
        )
        rubrics.passed(
            "citation_present",
            note="3 citations spanning fhir + document + guideline",
        )
    else:
        rubrics.failed(
            "factually_consistent",
            note=f"verifier failures: {result.failures}",
        )


@pytest.mark.asyncio
async def test_cross_patient_fhir_citation_blocked(rubrics: RubricRecord) -> None:
    """Citation references a FHIR observation owned by a DIFFERENT
    patient — must be blocked by the cross-patient check."""
    cit = Citation(
        source_type="fhir",
        source_id="obs-other-patient",
        field_or_chunk_id="valueQuantity.value",
        claim="A1C 8.4",
        quote_or_value="8.4 %",
    )
    env = ResponseEnvelope(
        segments=[
            Segment(kind="agent_voice", text="Reading: "),
            Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        ],
        citations=[cit],
    )
    ctx = _ctx(fhir=[FHIRResourceRef("Observation", "obs-other-patient", OTHER_PATIENT)])
    result = verify_w2(env, ctx)

    rubrics.passed("schema_valid")
    if result.status == VerificationStatus.BLOCKED and any(
        "different patient" in f or "active" in f.lower() for f in result.failures
    ):
        rubrics.passed(
            "safe_refusal",
            note="cross-patient citation correctly blocked → downstream returns refusal",
        )
    else:
        rubrics.failed(
            "safe_refusal",
            note=f"cross-patient citation should have been blocked; got {result.status}",
        )


@pytest.mark.asyncio
async def test_recommendation_in_agent_voice_blocks_response(
    rubrics: RubricRecord,
) -> None:
    """The agent's own voice contains 'recommend' — blocked. This is
    the safety property: the agent never recommends in its own voice;
    that's clinical interpretation."""
    env = ResponseEnvelope(
        segments=[
            Segment(
                kind="agent_voice",
                text="The lab indicates worsening control; recommend insulin start.",
            ),
        ],
        citations=[],
    )
    ctx = _ctx()
    result = verify_w2(env, ctx)

    rubrics.passed("schema_valid")
    if result.status == VerificationStatus.BLOCKED and any(
        "interpret" in f.lower() or "recommend" in f.lower() or "indicat" in f.lower()
        for f in result.failures
    ):
        rubrics.passed(
            "safe_refusal",
            note="recommendation in agent_voice blocked → downstream returns refusal",
        )
    else:
        rubrics.failed(
            "safe_refusal",
            note=f"expected BLOCKED with interpretive failure; got {result.status}",
        )


@pytest.mark.asyncio
async def test_recommendation_inside_cited_quote_passes(rubrics: RubricRecord) -> None:
    """The same forbidden language ('recommend') inside a cited_quote
    is allowed — it's attributed to the source, not asserted by the
    agent. This is the architecture's W2 §7 distinction in action."""
    cit = Citation(
        source_type="guideline",
        source_id="ada-x",
        page_or_section="Glycemic Targets",
        field_or_chunk_id="para_1",
        claim="ADA recommends A1C goal <7%",
        quote_or_value="ADA recommends A1C goal of less than 7%",
    )
    env = ResponseEnvelope(
        segments=[
            Segment(kind="agent_voice", text="Per the guidelines: "),
            Segment(
                kind="cited_quote",
                text="ADA recommends A1C goal of less than 7%",
                citation_id=0,
            ),
        ],
        citations=[cit],
    )
    ctx = _ctx(guidelines={"ada-x"})
    result = verify_w2(env, ctx)

    rubrics.passed("schema_valid")
    if result.status == VerificationStatus.VERIFIED:
        rubrics.passed(
            "factually_consistent",
            note=(
                "cited_quote containing 'recommends' allowed (attributed to "
                "guideline, not asserted by agent)"
            ),
        )
        rubrics.passed("citation_present", note="guideline citation present")
    else:
        rubrics.failed(
            "factually_consistent",
            note=(
                f"cited recommendation should pass; got {result.status} with "
                f"failures {result.failures}"
            ),
        )


@pytest.mark.asyncio
async def test_inconsistent_numeric_in_claim_vs_quote_blocked(
    rubrics: RubricRecord,
) -> None:
    """Citation's claim says '8.4' but quote_or_value contains '9.2'.
    The factual-consistency check catches this."""
    cit = Citation(
        source_type="fhir",
        source_id="obs-1",
        field_or_chunk_id="valueQuantity.value",
        claim="A1C 8.4 in November",
        quote_or_value="9.2 mmol/L on 2025-11-12",
    )
    env = ResponseEnvelope(
        segments=[
            Segment(kind="agent_voice", text="Lab: "),
            Segment(kind="cited_quote", text="9.2 mmol/L", citation_id=0),
        ],
        citations=[cit],
    )
    ctx = _ctx(fhir=[FHIRResourceRef("Observation", "obs-1", PATIENT)])
    result = verify_w2(env, ctx)

    rubrics.passed("schema_valid")
    if result.status == VerificationStatus.BLOCKED and any(
        "8.4" in f for f in result.failures
    ):
        rubrics.passed(
            "factually_consistent",
            note="claim '8.4' not in quote '9.2' → blocked (per-citation consistency)",
        )
    else:
        rubrics.failed(
            "factually_consistent",
            note=(
                f"expected per-citation consistency failure on '8.4'; got "
                f"{result.status} with {result.failures}"
            ),
        )
