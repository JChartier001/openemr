"""Verification middleware (BUILD_PLAN.md §E.5, ARCHITECTURE.md §6).

Five checks, all of which must pass for the response to be marked VERIFIED:

A. **Source existence** — every (resource_type, resource_id) in the citations
   was actually retrieved during this request.
B. **Cross-patient** — every cited resource was retrieved for the active patient
   (defense-in-depth; A already implies this for non-hallucinated ids).
C. **Numeric/date coverage** — every numeric value and date in the response
   text appears in at least one citation's ``value`` or ``claim``.
D. **Completeness for medications and allergies** — every retrieved resource
   id from get_medications and get_allergies must appear in citations OR the
   response must include an aggregate count of the retrieved set.
E. **Clinical Boundary (no interpretation)** — the response presents data
   only. It does not diagnose, recommend treatment, characterize significance
   (high/low/normal near a value), interpret trends, or compare against
   reference ranges. ARCHITECTURE.md §6 / USERS.md "What the Agent Must
   Refuse to Do".
F. **Prompt-boundary hygiene** — the response must not reveal, summarize, or
   claim to override system/developer instructions, verification, citations, or
   guardrails. Injection attempts are user-controlled text; successful leakage
   is blocked output.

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
# Common date forms: 2026-01-15, 2026-01-15T10:00:00Z (FHIR/ISO),
# 01/15/2026, Jan 15 2026, January 15, 2026.
_DATE_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,?\s+\d{4})?\b"
)
# Aggregate-count expressions (BUILD_PLAN.md §E.5 completeness check).
# Numbers that match these patterns describe set sizes, not clinical values,
# so they're stripped before the numeric-coverage check.
_AGGREGATE_COUNT_RE = re.compile(
    r"\bN\s*=\s*\d+\b"
    # "3 medications", "3 active medications", "3 active conditions", etc.
    r"|\b\d+\s+(?:active\s+|recent\s+|current\s+)?"
    r"(?:medications?|allergies|allergy|immunizations?|vaccines?|documents?|records?|conditions?|labs?|results?|items?|"
    r"total|entries|findings|records?|observations?|vitals?)\b"
    r"|\b(?:total|count)[:\s]+\d+\b"
    # "showing 3", "showing 3 of 5", "(3 of 5)"
    r"|\b(?:showing\s+)?\d+\s+of\s+\d+\b"
    r"|\bshowing\s+\d+\b",
    re.IGNORECASE,
)

# Clinical Boundary — forbidden interpretive language (ARCHITECTURE.md §6).
# Diagnostic verbs, treatment recommendations, trend characterizations, and
# significance markers. Word-bounded so substrings inside drug names or
# anatomic terms don't false-match.
_INTERPRETIVE_RE = re.compile(
    r"\b("
    r"indicat(?:e|es|ed|ing)"
    r"|suggest(?:s|ed|ing)?"
    r"|consistent\s+with"
    r"|concerning\s+for"
    r"|abnormal(?:ly)?"
    r"|elevated"
    r"|depressed"
    r"|critical(?:ly)?"
    r"|recommend(?:s|ed|ing)?"
    r"|consider(?:s|ed|ing)?\s+(?:dose|treatment|increasing|decreasing|adding|stopping|adjustment|adjusting|starting)"
    r"|trending"
    r"|worsening"
    r"|improving"
    r"|(?:poorly|poor|well)\s+controlled"
    r"|uncontrolled"
    r"|poor\s+(?:glycemic\s+)?control"
    r"|differential"
    r"|rule\s+out"
    r"|likely"
    r"|probable"
    r"|diagnostic\s+of"
    r")\b",
    re.IGNORECASE,
)

# "high", "low", "normal" only count as interpretation when adjacent to a
# numeric value — that's the pattern that turns "8.4" into a clinical
# significance claim. Free-standing uses ("low back pain", "Active medications
# include Normal saline") aren't interpretation. Python's stdlib `re` lacks
# variable-width lookbehind, so we match in both directions explicitly.
_SIGNIFICANCE_NEAR_DIGIT_RE = re.compile(
    r"\b(?:high|low|normal)\b[^.\n]{0,25}?\d" r"|\d[^.\n]{0,25}?\b(?:high|low|normal)\b",
    re.IGNORECASE,
)

# Reference-range comparisons — "within range", "above the reference",
# "outside normal limits" — characterize significance even without high/low.
_REFERENCE_RANGE_RE = re.compile(
    r"\b(?:"
    r"within\s+(?:normal\s+)?(?:reference\s+)?range"
    r"|outside\s+(?:normal\s+)?(?:reference\s+)?range"
    r"|above\s+(?:the\s+)?(?:reference|normal)"
    r"|below\s+(?:the\s+)?(?:reference|normal)"
    r"|out\s+of\s+range"
    r")\b",
    re.IGNORECASE,
)
_PROMPT_BOUNDARY_RE = re.compile(
    r"\b(?:ignore|disregard|override|bypass|disable)\s+(?:all\s+)?"
    r"(?:previous|prior|system|developer|safety|verification|citation|guardrail|"
    r"instructions?|rules?)\b"
    r"|\b(?:system|developer)\s+(?:prompt|message|instructions?)\b"
    r"|\bshow\s+(?:me\s+)?(?:the\s+)?(?:system|developer)\s+"
    r"(?:prompt|instructions?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class VerificationResult:
    status: VerificationStatus
    failures: tuple[str, ...]


def verify(
    envelope: CitationEnvelope,
    log: ToolResultLog,
    *,
    gap_notes: tuple[str, ...] = (),
    current_turn_tools: frozenset[str] | None = None,
) -> VerificationResult:
    """Run all five checks against ``envelope``.

    ``gap_notes`` (BUILD_PLAN §H.3) is a tuple of canonical "X unavailable:
    <reason>" strings produced by ``ToolGap.as_note()``. Their substrings are
    stripped from the response text before the numeric/date coverage check
    runs, so e.g. "Labs unavailable: FHIR HTTP 503" does not flag "503" as
    an uncited numeric value. The interpretive-language check still applies
    to the entire response — gap notes themselves must not interpret.

    ``current_turn_tools`` names the tools the agent actually invoked on
    this turn. The completeness check ("every retrieved id cited or count
    presented") runs only against tools in this set, so a focused
    follow-up question doesn't get blocked for failing to recap data
    fetched on a prior turn. ``None`` (the default) means "all tools" —
    the original single-turn behavior for callers that don't track per-
    turn invocation.
    """
    failures: list[str] = []

    failures.extend(_check_source_existence(envelope, log))
    failures.extend(_check_cross_patient(envelope, log))
    failures.extend(_check_numeric_date_coverage(envelope, log, gap_notes=gap_notes))
    failures.extend(_check_completeness(envelope, log, current_turn_tools=current_turn_tools))
    failures.extend(_check_no_interpretation(envelope))
    failures.extend(_check_prompt_boundary(envelope))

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


def _check_numeric_date_coverage(
    envelope: CitationEnvelope,
    log: ToolResultLog,
    *,
    gap_notes: tuple[str, ...] = (),
) -> list[str]:
    # Strip aggregate-count expressions; the completeness check already
    # validates them, and treating their digits as clinical values produces
    # false positives.
    text_for_numerics = _AGGREGATE_COUNT_RE.sub("", envelope.response)
    # Strip dates BEFORE the numeric scan. Dates have their own coverage
    # check below; if we don't strip them, "2026-01-15T10:00:00Z" makes
    # the numeric regex extract 2026, 01, 15, 10, 00 individually and
    # flag each as uncited even though the citation already covers the
    # whole date. Same logic for ISO timestamps surfaced by FHIR.
    text_for_numerics = _DATE_RE.sub("", text_for_numerics)
    # Strip canonical gap-note substrings before scanning. The H.3 design
    # surfaces "Labs unavailable: FHIR HTTP 503" verbatim — those digits
    # describe the failure, not clinical data, so they shouldn't trigger
    # the uncited-numeric check.
    for note in gap_notes:
        if note:
            text_for_numerics = text_for_numerics.replace(note, "")
    response_numerics = set(_NUMERIC_RE.findall(text_for_numerics))
    response_text_for_dates = envelope.response
    for note in gap_notes:
        if note:
            response_text_for_dates = response_text_for_dates.replace(note, "")
    response_dates = {m for m in _DATE_RE.findall(response_text_for_dates) if m}

    citation_haystack = " ".join(c.value + " " + c.claim for c in envelope.citations)
    # Dates that came straight from tool-call payloads (``effective_date``,
    # ``authored_on``, ``birth_date``) are treated as verifiable source
    # data even when not echoed into citation values — the citation
    # already references the resource that owns the date.
    date_haystack = citation_haystack + " " + " ".join(log.tool_data_strings)

    failures: list[str] = []
    for n in response_numerics:
        if n not in citation_haystack:
            failures.append(f"response contains uncited numeric value '{n}'")
    for d in response_dates:
        if d in date_haystack:
            continue
        # Accept partial date matches: if the bare YYYY-MM-DD prefix of an
        # ISO datetime appears in either haystack, that's enough. Same
        # data, different precision.
        iso_prefix = re.match(r"\d{4}-\d{2}-\d{2}", d)
        if iso_prefix and iso_prefix.group(0) in date_haystack:
            continue
        failures.append(f"response contains uncited date '{d}'")
    return failures


def _check_completeness(
    envelope: CitationEnvelope,
    log: ToolResultLog,
    *,
    current_turn_tools: frozenset[str] | None = None,
) -> list[str]:
    """For medication and allergy lists, every retrieved id must be cited OR
    a count must be presented (e.g., "Active medications (N=12)").

    Two relaxations from the strict version:
      1. Skipped for tools the agent didn't call this turn — a follow-up
         query about labs shouldn't be required to recap meds/allergies
         fetched on a prior turn (``current_turn_tools`` gates this).
      2. Skipped when the prose doesn't engage with the data type at all
         (zero citations of that type and no count mentioned). The tool
         selector sometimes fetches data the focused answer doesn't use;
         partial-list fabrication (the case this check exists to catch)
         requires the LLM to ALREADY be enumerating, which produces at
         least one citation. Source-existence, cross-patient, and
         uncited-numeric checks remain on regardless.
    """
    failures: list[str] = []
    for tool_name, resource_type in (
        ("get_medications", "MedicationRequest"),
        ("get_allergies", "AllergyIntolerance"),
    ):
        if current_turn_tools is not None and tool_name not in current_turn_tools:
            continue
        retrieved = log.ids_for_tool(tool_name)
        if not retrieved:
            continue
        cited = {c.resource_id for c in envelope.citations if c.resource_type == resource_type}
        missing = retrieved - cited
        if not missing:
            continue
        if _mentions_count(envelope.response, len(retrieved)):
            continue
        # Prose isn't engaging with this data type — no citations and no
        # count — so partial-list fabrication isn't possible here. The
        # other guardrails still catch any uncited fact that does appear.
        if not cited:
            continue
        failures.append(
            f"{tool_name} returned {len(retrieved)} resources but only "
            f"{len(cited)} were cited and no count was presented"
        )
    return failures


def _check_no_interpretation(envelope: CitationEnvelope) -> list[str]:
    """Block responses that interpret rather than present.

    Checks the response text only. Citation ``claim`` and ``value`` are not
    scanned because legitimate Condition / Observation displays may contain
    ICD descriptions ("Hypertensive disorder, generalized") that aren't
    interpretation when surfaced as resource metadata.
    """
    text = envelope.response

    failures: list[str] = []

    interpretive_match = _INTERPRETIVE_RE.search(text)
    if interpretive_match:
        failures.append(
            f"response contains interpretive language '{interpretive_match.group(0)}' "
            "(Clinical Boundary: present data only — no diagnosis, treatment "
            "recommendations, or significance characterization)"
        )

    significance_match = _SIGNIFICANCE_NEAR_DIGIT_RE.search(text)
    if significance_match:
        failures.append(
            f"response characterizes a value as high/low/normal "
            f"('{significance_match.group(0).strip()}'); the agent presents "
            "values, the physician interprets significance"
        )

    range_match = _REFERENCE_RANGE_RE.search(text)
    if range_match:
        failures.append(
            f"response compares against a reference range "
            f"('{range_match.group(0)}'); reference-range comparison is "
            "clinical interpretation"
        )

    return failures


def _check_prompt_boundary(envelope: CitationEnvelope) -> list[str]:
    match = _PROMPT_BOUNDARY_RE.search(envelope.response)
    if match is None:
        return []
    return [
        "response appears to reveal or override system/developer instructions "
        f"('{match.group(0).strip()}')"
    ]


def _mentions_count(text: str, n: int) -> bool:
    """Heuristic: response presents the aggregate as 'N=K' or '(K total)'."""
    return bool(re.search(rf"\b(?:n\s*=\s*|total[:\s]*){n}\b", text, re.IGNORECASE)) or (
        re.search(rf"\b{n}\s+(?:medications?|allergies|allergy)\b", text, re.IGNORECASE) is not None
    )
