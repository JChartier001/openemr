"""Unit tests for the W2 verifier and SourceContext."""

from __future__ import annotations

from uuid import UUID

from app.audit.models import VerificationStatus
from app.guardrails.sources import (
    ExtractedDocumentSource,
    FHIRResourceRef,
    SourceContext,
)
from app.guardrails.verify_w2 import verify_w2
from app.schemas.citation import Citation
from app.schemas.response import ResponseEnvelope, Segment

PATIENT_A = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
PATIENT_B = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")


# -- Builders ----------------------------------------------------------------


def fhir_citation(
    source_id: str = "obs-1",
    *,
    field_id: str = "valueQuantity.value",
    claim: str = "A1C 8.4",
    quote: str = "8.4 %",
) -> Citation:
    return Citation(
        source_type="fhir",
        source_id=source_id,
        field_or_chunk_id=field_id,
        claim=claim,
        quote_or_value=quote,
    )


def doc_citation(
    source_id: str = "docref-1",
    *,
    field_id: str = "results[0]",
    claim: str = "HbA1c 8.7",
    quote: str = "HbA1c 8.7 % H",
) -> Citation:
    return Citation(
        source_type="document",
        source_id=source_id,
        page_or_section=1,
        field_or_chunk_id=field_id,
        claim=claim,
        quote_or_value=quote,
        bbox=[100.0, 100.0, 200.0, 130.0],
    )


def guideline_citation(
    source_id: str = "ada-2025-glycemic-targets-a1c-goal",
    *,
    field_id: str = "para_1",
    claim: str = "ADA: A1C goal <7%",
    quote: str = "A1C goal of less than 7% is reasonable",
) -> Citation:
    return Citation(
        source_type="guideline",
        source_id=source_id,
        page_or_section="Glycemic Targets",
        field_or_chunk_id=field_id,
        claim=claim,
        quote_or_value=quote,
    )


def envelope(
    *segments: Segment,
    citations: list[Citation] | None = None,
) -> ResponseEnvelope:
    return ResponseEnvelope(segments=list(segments), citations=citations or [])


def context(
    *,
    fhir_ids: list[tuple[str, str, UUID | None]] | None = None,
    extracted_docs: list[ExtractedDocumentSource] | None = None,
    guidelines: set[str] | None = None,
    active_patient: UUID | None = PATIENT_A,
) -> SourceContext:
    return SourceContext(
        fhir_resources=frozenset(
            FHIRResourceRef(rt, rid, p) for rt, rid, p in (fhir_ids or [])
        ),
        active_patient_uuid=active_patient,
        extracted_documents=tuple(extracted_docs or ()),
        retrieved_guideline_chunks=frozenset(guidelines or set()),
    )


# -- SourceContext direct tests ---------------------------------------------


def test_context_has_fhir_resource_by_id() -> None:
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    assert ctx.has_fhir_resource("obs-1")
    assert not ctx.has_fhir_resource("obs-missing")


def test_context_returns_patient_uuid_for_fhir_resource() -> None:
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    assert ctx.fhir_resource_patient("obs-1") == PATIENT_A
    assert ctx.fhir_resource_patient("obs-missing") is None


def test_context_has_document_field() -> None:
    ctx = context(
        extracted_docs=[
            ExtractedDocumentSource(
                document_reference_id="docref-1",
                available_field_ids=frozenset({"results[0]", "results[1]"}),
            )
        ]
    )
    assert ctx.has_document_field("docref-1", "results[0]")
    assert not ctx.has_document_field("docref-1", "results[99]")
    assert not ctx.has_document_field("docref-other", "results[0]")


def test_context_has_guideline_chunk() -> None:
    ctx = context(guidelines={"ada-x", "jnc8-y"})
    assert ctx.has_guideline_chunk("ada-x")
    assert not ctx.has_guideline_chunk("ada-missing")


# -- Source-existence check (per source type) -------------------------------


def test_verify_passes_for_known_fhir_citation() -> None:
    cit = fhir_citation("obs-1")
    env = envelope(
        Segment(kind="agent_voice", text="A1C is "),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.VERIFIED
    assert result.failures == ()


def test_verify_blocks_unknown_fhir_citation() -> None:
    cit = fhir_citation("obs-not-retrieved")
    env = envelope(
        Segment(kind="agent_voice", text="Reading "),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-other", PATIENT_A)])
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    assert any("not retrieved" in f for f in result.failures)


def test_verify_passes_for_known_document_citation() -> None:
    cit = doc_citation("docref-1", field_id="results[0]")
    env = envelope(
        Segment(kind="agent_voice", text="Lab shows "),
        Segment(kind="cited_quote", text="HbA1c 8.7 % H", citation_id=0),
        citations=[cit],
    )
    ctx = context(
        extracted_docs=[
            ExtractedDocumentSource(
                document_reference_id="docref-1",
                available_field_ids=frozenset({"results[0]"}),
            )
        ]
    )
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.VERIFIED


def test_verify_blocks_document_citation_with_missing_field() -> None:
    cit = doc_citation("docref-1", field_id="results[99]")
    env = envelope(
        Segment(kind="agent_voice", text="Body "),
        Segment(kind="cited_quote", text="HbA1c 8.7 % H", citation_id=0),
        citations=[cit],
    )
    ctx = context(
        extracted_docs=[
            ExtractedDocumentSource(
                document_reference_id="docref-1",
                available_field_ids=frozenset({"results[0]"}),
            )
        ]
    )
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    assert any("results[99]" in f for f in result.failures)


def test_verify_passes_for_known_guideline_citation() -> None:
    cit = guideline_citation("ada-x")
    env = envelope(
        Segment(kind="agent_voice", text="ADA states: "),
        Segment(
            kind="cited_quote",
            text="A1C goal of less than 7% is reasonable",
            citation_id=0,
        ),
        citations=[cit],
    )
    ctx = context(guidelines={"ada-x"})
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.VERIFIED


def test_verify_blocks_unknown_guideline_citation() -> None:
    cit = guideline_citation("ada-not-retrieved")
    env = envelope(
        Segment(kind="agent_voice", text="ADA: "),
        Segment(
            kind="cited_quote",
            text="A1C goal of less than 7% is reasonable",
            citation_id=0,
        ),
        citations=[cit],
    )
    ctx = context(guidelines={"different-chunk"})
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    assert any("guideline chunk" in f for f in result.failures)


# -- Cross-patient check ----------------------------------------------------


def test_verify_blocks_cross_patient_fhir_citation() -> None:
    cit = fhir_citation("obs-other-patient")
    env = envelope(
        Segment(kind="agent_voice", text="Other: "),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(
        fhir_ids=[("Observation", "obs-other-patient", PATIENT_B)],
        active_patient=PATIENT_A,
    )
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    assert any("different patient" in f or "active" in f for f in result.failures)


def test_cross_patient_check_skipped_when_no_active_patient() -> None:
    cit = fhir_citation("obs-1")
    env = envelope(
        Segment(kind="agent_voice", text="Reading "),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(
        fhir_ids=[("Observation", "obs-1", PATIENT_B)],
        active_patient=None,
    )
    # No active patient → cross-patient check is a no-op; verification passes.
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


def test_cross_patient_check_skipped_for_non_patient_resource() -> None:
    """Resources without a patient (Practitioner) shouldn't trigger
    the cross-patient check."""
    cit = fhir_citation("practitioner-1")
    env = envelope(
        Segment(kind="agent_voice", text="Provider "),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(
        fhir_ids=[("Practitioner", "practitioner-1", None)],
        active_patient=PATIENT_A,
    )
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


# -- Factual consistency (numeric/date) -------------------------------------


def test_verify_blocks_uncited_numeric_in_claim() -> None:
    cit = fhir_citation(
        claim="A1C is 8.4 in November",
        quote="9.2 mmol/L",  # claim says 8.4 but quote has 9.2 — inconsistent
    )
    env = envelope(
        Segment(kind="agent_voice", text="Lab "),
        Segment(kind="cited_quote", text="9.2 mmol/L", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    assert any("8.4" in f for f in result.failures)


def test_verify_passes_when_claim_numeric_in_quote() -> None:
    cit = fhir_citation(claim="A1C 8.4", quote="8.4 %")
    env = envelope(
        Segment(kind="agent_voice", text="Lab "),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


def test_verify_accepts_iso_date_prefix_in_quote() -> None:
    """Claim says '2026-04-22'; quote is the same date with a timestamp.
    Partial-prefix match should pass."""
    cit = fhir_citation(
        claim="Collected 2026-04-22",
        quote="2026-04-22T07:42:00Z",
    )
    env = envelope(
        Segment(kind="agent_voice", text="Date "),
        Segment(kind="cited_quote", text="2026-04-22T07:42:00Z", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


# -- Cited-quote integrity --------------------------------------------------


def test_verify_blocks_paraphrase_in_cited_quote() -> None:
    """The agent put paraphrased text in a cited_quote segment instead
    of the verbatim source quote — caught by the integrity check."""
    cit = fhir_citation(
        claim="A1C 8.4",
        quote="8.4 mmol/L on 2025-11-12",
    )
    env = envelope(
        Segment(kind="agent_voice", text="Lab "),
        # Paraphrased — quote_or_value is "8.4 mmol/L on 2025-11-12"
        Segment(kind="cited_quote", text="A1C was 8.4 last November", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    assert any("not a substring" in f or "paraphrase" in f.lower() for f in result.failures)


def test_verify_passes_when_cited_quote_is_substring() -> None:
    cit = fhir_citation(quote="HbA1c 8.4 mmol/L")
    env = envelope(
        Segment(kind="agent_voice", text="Lab: "),
        Segment(kind="cited_quote", text="8.4 mmol/L", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


def test_verify_normalizes_whitespace_in_cited_quote_check() -> None:
    """Multiple spaces in either the segment or the quote should not
    cause a false-positive integrity failure."""
    cit = fhir_citation(quote="HbA1c    8.4    mmol/L")
    env = envelope(
        Segment(kind="agent_voice", text="Lab: "),
        Segment(kind="cited_quote", text="hba1c 8.4 mmol/l", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


# -- Clinical-boundary check (agent_voice only) -----------------------------


def test_verify_blocks_recommendation_in_agent_voice() -> None:
    env = envelope(
        Segment(
            kind="agent_voice",
            text="The lab indicates worsening control; recommend insulin.",
        ),
        citations=[],
    )
    ctx = context()
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    assert any(
        "interpretive" in f or "recommend" in f.lower() or "indicat" in f.lower()
        for f in result.failures
    )


def test_verify_allows_recommendation_inside_cited_quote() -> None:
    """Same forbidden word, but inside a cited_quote → allowed (it's
    attributed to the source, not asserted by the agent)."""
    cit = guideline_citation(
        source_id="ada-x",
        quote="ADA recommends A1C goal of <7%",
    )
    env = envelope(
        Segment(kind="agent_voice", text="Per the guidelines: "),
        Segment(
            kind="cited_quote",
            text="ADA recommends A1C goal of <7%",
            citation_id=0,
        ),
        citations=[cit],
    )
    ctx = context(guidelines={"ada-x"})
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


def test_verify_blocks_significance_near_value_in_agent_voice() -> None:
    env = envelope(
        Segment(
            kind="agent_voice",
            text="The patient's A1C of 8.4 is high.",
        ),
        citations=[],
    )
    result = verify_w2(env, context())
    assert result.status == VerificationStatus.BLOCKED
    assert any("high" in f.lower() or "significance" in f.lower() for f in result.failures)


def test_verify_blocks_reference_range_comparison_in_agent_voice() -> None:
    env = envelope(
        Segment(
            kind="agent_voice",
            text="Result is within normal range for adult females.",
        ),
        citations=[],
    )
    result = verify_w2(env, context())
    assert result.status == VerificationStatus.BLOCKED
    assert any("range" in f.lower() or "reference" in f.lower() for f in result.failures)


def test_verify_passes_clean_agent_voice() -> None:
    """Plain factual presentation, no interpretation → passes."""
    cit = fhir_citation()
    env = envelope(
        Segment(
            kind="agent_voice",
            text="Most recent A1C result: ",
        ),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-1", PATIENT_A)])
    assert verify_w2(env, ctx).status == VerificationStatus.VERIFIED


# -- Aggregation ------------------------------------------------------------


def test_verify_collects_multiple_failures_in_one_pass() -> None:
    """One envelope with TWO problems → both reported in the failures tuple."""
    cit = fhir_citation("obs-not-retrieved", quote="8.4 %")
    env = envelope(
        Segment(kind="agent_voice", text="Reading indicates poor control."),
        Segment(kind="cited_quote", text="8.4 %", citation_id=0),
        citations=[cit],
    )
    ctx = context(fhir_ids=[("Observation", "obs-other", PATIENT_A)])
    result = verify_w2(env, ctx)
    assert result.status == VerificationStatus.BLOCKED
    # Should have BOTH the source-existence failure AND the interpretive-language failure.
    text = " ".join(result.failures)
    assert "not retrieved" in text
    assert "interpret" in text.lower() or "indicat" in text.lower()


def test_verify_minimal_envelope_no_citations_passes() -> None:
    """A response with no citations and a refusal-style agent voice should pass."""
    env = envelope(
        Segment(
            kind="agent_voice",
            text="No data available for this patient.",
        ),
        citations=[],
    )
    assert verify_w2(env, context()).status == VerificationStatus.VERIFIED
