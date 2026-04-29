"""Verification middleware (BUILD_PLAN.md §E.5).

Four checks, all of which must pass for the response to be marked VERIFIED:

A. **Source existence** — every (resource_type, resource_id) in the citations
   was actually retrieved during this request.
B. **Cross-patient** — every cited resource was retrieved for the active patient
   (defense-in-depth; A already implies this for non-hallucinated ids).
C. **Numeric/date coverage** — every numeric value and date in the response
   text appears in at least one citation's ``value`` or ``claim``.
D. **Completeness for medications and allergies** — every retrieved resource
   id from get_medications and get_allergies must appear in citations OR the
   response must include an aggregate count of the retrieved set.

On failure, the result is BLOCKED and the caller substitutes a bounded
structured fallback (BUILD_PLAN.md §E.6).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.agents.envelope import CitationEnvelope
from app.agents.tool_results import ToolResultLog
from app.audit.models import VerificationStatus

_NUMERIC_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
# Common date forms: 2026-01-15, 01/15/2026, Jan 15 2026, January 15, 2026.
_DATE_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,?\s+\d{4})?\b"
)
# Aggregate-count expressions (BUILD_PLAN.md §E.5 completeness check).
# Numbers that match these patterns describe set sizes, not clinical values,
# so they're stripped before the numeric-coverage check.
_AGGREGATE_COUNT_RE = re.compile(
    r"\bN\s*=\s*\d+\b"
    r"|\b\d+\s+(?:medications?|allergies|allergy|conditions?|labs?|results?|items?|total|entries|findings|records?)\b"
    r"|\b(?:total|count)[:\s]+\d+\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class VerificationResult:
    status: VerificationStatus
    failures: tuple[str, ...]


def verify(envelope: CitationEnvelope, log: ToolResultLog) -> VerificationResult:
    failures: list[str] = []

    failures.extend(_check_source_existence(envelope, log))
    failures.extend(_check_cross_patient(envelope, log))
    failures.extend(_check_numeric_date_coverage(envelope))
    failures.extend(_check_completeness(envelope, log))

    if failures:
        return VerificationResult(status=VerificationStatus.BLOCKED, failures=tuple(failures))
    return VerificationResult(status=VerificationStatus.VERIFIED, failures=())


def _check_source_existence(envelope: CitationEnvelope, log: ToolResultLog) -> list[str]:
    retrieved = log.all_resource_ids()
    failures: list[str] = []
    for citation in envelope.citations:
        if (citation.resource_type, citation.resource_id) not in retrieved:
            failures.append(
                f"citation references {citation.resource_type}/{citation.resource_id} "
                "which was not retrieved in this request"
            )
    return failures


def _check_cross_patient(envelope: CitationEnvelope, log: ToolResultLog) -> list[str]:
    if log.active_patient_uuid is None:
        return []
    failures: list[str] = []
    for r in log.results:
        if r.patient_uuid is None or r.patient_uuid == log.active_patient_uuid:
            continue
        cited_ids = {c.resource_id for c in envelope.citations}
        cross_ids = cited_ids & set(r.fhir_resource_ids)
        if cross_ids:
            failures.append(
                f"citations reference resources retrieved for a different patient: "
                f"{sorted(cross_ids)}"
            )
    return failures


def _check_numeric_date_coverage(envelope: CitationEnvelope) -> list[str]:
    # Strip aggregate-count expressions; the completeness check already
    # validates them, and treating their digits as clinical values produces
    # false positives.
    text_for_numerics = _AGGREGATE_COUNT_RE.sub("", envelope.response)
    response_numerics = set(_NUMERIC_RE.findall(text_for_numerics))
    response_dates = {m for m in _DATE_RE.findall(envelope.response) if m}

    citation_haystack = " ".join(c.value + " " + c.claim for c in envelope.citations)

    failures: list[str] = []
    for n in response_numerics:
        if n not in citation_haystack:
            failures.append(f"response contains uncited numeric value '{n}'")
    for d in response_dates:
        if d not in citation_haystack:
            failures.append(f"response contains uncited date '{d}'")
    return failures


def _check_completeness(envelope: CitationEnvelope, log: ToolResultLog) -> list[str]:
    """For medication and allergy lists, every retrieved id must be cited OR
    a count must be presented (e.g., "Active medications (N=12)")."""
    failures: list[str] = []
    for tool_name, resource_type in (
        ("get_medications", "MedicationRequest"),
        ("get_allergies", "AllergyIntolerance"),
    ):
        retrieved = log.ids_for_tool(tool_name)
        if not retrieved:
            continue
        cited = {c.resource_id for c in envelope.citations if c.resource_type == resource_type}
        missing = retrieved - cited
        if not missing:
            continue
        if _mentions_count(envelope.response, len(retrieved)):
            continue
        failures.append(
            f"{tool_name} returned {len(retrieved)} resources but only "
            f"{len(cited)} were cited and no count was presented"
        )
    return failures


def _mentions_count(text: str, n: int) -> bool:
    """Heuristic: response presents the aggregate as 'N=K' or '(K total)'."""
    return bool(re.search(rf"\b(?:n\s*=\s*|total[:\s]*){n}\b", text, re.IGNORECASE)) or (
        re.search(rf"\b{n}\s+(?:medications?|allergies|allergy)\b", text, re.IGNORECASE) is not None
    )
