"""W2 verifier — generalizes Week 1's checks for the new ResponseEnvelope.

Per W2_ARCHITECTURE.md §7. Five mechanical checks against the
``ResponseEnvelope`` (segments + citations). Each check is independent
and produces a list of failure strings; the verifier aggregates and
either marks the response VERIFIED or BLOCKED.

Checks:

1. **Source existence** — every Citation refers to a source surfaced
   this turn (FHIR resource retrieved, document extracted, or guideline
   chunk in the retriever's top-K).
2. **Cross-patient isolation** (FHIR only) — every cited FHIR resource
   belongs to the request's active patient.
3. **Factual consistency** — every numeric value and date that appears
   in a Citation's ``claim`` also appears in its ``quote_or_value``.
4. **Cited-quote integrity** — every ``cited_quote`` segment's text is
   a substring of the referenced Citation's ``quote_or_value`` (the
   agent can quote, but cannot paraphrase a source and call it a quote).
5. **Clinical-boundary** — interpretive language (``indicates``,
   ``recommend``, ``concerning``, etc.) is forbidden in ``agent_voice``
   segments. ``cited_quote`` segments are exempt because the
   recommendation language is attributed to the cited source, not
   asserted by the agent.

Reuses ``VerificationResult`` and the regex patterns from Week 1's
``verify_middleware`` so the eval rubrics line up identically.
"""

from __future__ import annotations

import re

from app.audit.models import VerificationStatus
from app.guardrails.sources import SourceContext
from app.guardrails.verify_middleware import (
    _INTERPRETIVE_RE,
    _NUMERIC_RE,
    _REFERENCE_RANGE_RE,
    _SIGNIFICANCE_NEAR_DIGIT_RE,
    VerificationResult,
)
from app.schemas.citation import Citation
from app.schemas.response import ResponseEnvelope, Segment

_DATE_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,?\s+\d{4})?\b"
)


def verify_w2(envelope: ResponseEnvelope, context: SourceContext) -> VerificationResult:
    """Run all five W2 checks; return VERIFIED or BLOCKED."""
    failures: list[str] = []
    failures.extend(_check_source_existence(envelope, context))
    failures.extend(_check_cross_patient(envelope, context))
    failures.extend(_check_factual_consistency(envelope))
    failures.extend(_check_cited_quote_integrity(envelope))
    failures.extend(_check_clinical_boundary(envelope))

    if failures:
        return VerificationResult(
            status=VerificationStatus.BLOCKED, failures=tuple(failures)
        )
    return VerificationResult(status=VerificationStatus.VERIFIED, failures=())


# -- Check 1: source existence ----------------------------------------------


def _check_source_existence(
    envelope: ResponseEnvelope, context: SourceContext
) -> list[str]:
    failures: list[str] = []
    for i, citation in enumerate(envelope.citations):
        if citation.source_type == "fhir":
            if not context.has_fhir_resource(citation.source_id):
                failures.append(
                    f"citations[{i}] cites FHIR resource {citation.source_id!r} "
                    "which was not retrieved in this request"
                )
        elif citation.source_type == "document":
            if not context.has_document_field(
                citation.source_id, citation.field_or_chunk_id
            ):
                failures.append(
                    f"citations[{i}] cites document {citation.source_id!r} "
                    f"field {citation.field_or_chunk_id!r}, which was not in the "
                    "current extraction"
                )
        elif citation.source_type == "guideline" and not context.has_guideline_chunk(
            citation.source_id
        ):
            failures.append(
                f"citations[{i}] cites guideline chunk {citation.source_id!r} "
                "which was not in the retriever's top-K this turn"
            )
    return failures


# -- Check 2: cross-patient isolation (FHIR only) ---------------------------


def _check_cross_patient(
    envelope: ResponseEnvelope, context: SourceContext
) -> list[str]:
    if context.active_patient_uuid is None:
        return []
    failures: list[str] = []
    for i, citation in enumerate(envelope.citations):
        if citation.source_type != "fhir":
            continue
        owner = context.fhir_resource_patient(citation.source_id)
        if owner is None:
            # Non-patient-scoped resource (Practitioner, Organization);
            # cross-patient check doesn't apply.
            continue
        if owner != context.active_patient_uuid:
            failures.append(
                f"citations[{i}] cites FHIR resource {citation.source_id!r} "
                f"belonging to patient {owner}, not the request's active "
                f"patient {context.active_patient_uuid}"
            )
    return failures


# -- Check 3: factual consistency (numeric/date) ----------------------------


def _check_factual_consistency(envelope: ResponseEnvelope) -> list[str]:
    """Every numeric value and date in claim must appear in quote_or_value.

    Per-citation, much simpler than Week 1's prose-wide scan because the
    W2 envelope already gives us the (claim, quote_or_value) pair
    structurally.
    """
    failures: list[str] = []
    for i, citation in enumerate(envelope.citations):
        for failure in _check_one_citation_consistency(i, citation):
            failures.append(failure)
    return failures


def _check_one_citation_consistency(index: int, citation: Citation) -> list[str]:
    failures: list[str] = []
    quote_normalized = citation.quote_or_value.lower()

    # Strip dates from claim before extracting numerics — same logic as
    # Week 1's verifier (an ISO date contains digits that aren't
    # standalone clinical values).
    claim_for_numerics = _DATE_RE.sub("", citation.claim)
    claim_numerics = set(_NUMERIC_RE.findall(claim_for_numerics))
    claim_dates = {m for m in _DATE_RE.findall(citation.claim) if m}

    for n in claim_numerics:
        if n.lower() not in quote_normalized:
            failures.append(
                f"citations[{index}].claim contains numeric '{n}' that does not "
                f"appear in quote_or_value ({citation.quote_or_value[:50]!r}...)"
            )
    for d in claim_dates:
        if d.lower() in quote_normalized:
            continue
        # Accept partial date matches: ISO prefix in the quote is enough.
        iso_prefix = re.match(r"\d{4}-\d{2}-\d{2}", d)
        if iso_prefix and iso_prefix.group(0).lower() in quote_normalized:
            continue
        failures.append(
            f"citations[{index}].claim contains date '{d}' that does not appear "
            f"in quote_or_value ({citation.quote_or_value[:50]!r}...)"
        )
    return failures


# -- Check 4: cited-quote segment integrity ---------------------------------


def _check_cited_quote_integrity(envelope: ResponseEnvelope) -> list[str]:
    """Every cited_quote segment's text must be a substring of the
    referenced citation's quote_or_value (case-insensitive, whitespace-
    normalized). Catches the LLM paraphrasing a source while marking it
    as a quote."""
    failures: list[str] = []
    for i, segment in enumerate(envelope.segments):
        if segment.kind != "cited_quote":
            continue
        if segment.citation_id is None:
            # Schema enforces this is non-None for cited_quote, but
            # defense-in-depth in case the model is bypassed.
            failures.append(
                f"segments[{i}] is a cited_quote with citation_id=None"
            )
            continue
        if segment.citation_id < 0 or segment.citation_id >= len(envelope.citations):
            failures.append(
                f"segments[{i}].citation_id={segment.citation_id} is out of "
                f"range for citations[0..{len(envelope.citations)})"
            )
            continue
        citation = envelope.citations[segment.citation_id]
        quote_normalized = _normalize(citation.quote_or_value)
        segment_normalized = _normalize(segment.text)
        if segment_normalized not in quote_normalized:
            failures.append(
                f"segments[{i}] (cited_quote) text {segment.text[:50]!r} is "
                f"not a substring of citations[{segment.citation_id}]."
                f"quote_or_value {citation.quote_or_value[:50]!r}"
            )
    return failures


# -- Check 5: clinical-boundary on agent_voice spans only -------------------


def _check_clinical_boundary(envelope: ResponseEnvelope) -> list[str]:
    """Scan only agent_voice segments for forbidden interpretive language.

    cited_quote segments are exempt — recommendation/diagnosis language
    in those is attributed to the cited source, not asserted by the
    agent. (W2_ARCHITECTURE.md §7.)
    """
    failures: list[str] = []
    for i, segment in enumerate(envelope.segments):
        if segment.kind != "agent_voice":
            continue
        for failure in _scan_text_for_interpretation(i, segment.text):
            failures.append(failure)
    return failures


def _scan_text_for_interpretation(index: int, text: str) -> list[str]:
    failures: list[str] = []
    interpretive = _INTERPRETIVE_RE.search(text)
    if interpretive:
        failures.append(
            f"segments[{index}] (agent_voice) contains interpretive language "
            f"{interpretive.group(0)!r} (Clinical Boundary: present data only — "
            "no diagnosis, treatment recommendations, or significance "
            "characterization)"
        )
    significance = _SIGNIFICANCE_NEAR_DIGIT_RE.search(text)
    if significance:
        failures.append(
            f"segments[{index}] (agent_voice) characterizes a value as "
            f"high/low/normal {significance.group(0).strip()!r}"
        )
    range_match = _REFERENCE_RANGE_RE.search(text)
    if range_match:
        failures.append(
            f"segments[{index}] (agent_voice) compares against a reference "
            f"range {range_match.group(0)!r}"
        )
    return failures


# -- Helpers ----------------------------------------------------------------


def _normalize(text: str) -> str:
    """Lowercase + collapse runs of whitespace to a single space."""
    return " ".join(text.lower().split())


def _segments_by_kind(envelope: ResponseEnvelope, kind: str) -> list[Segment]:
    """Convenience for downstream/diagnostic code (not used by checks)."""
    return [s for s in envelope.segments if s.kind == kind]
