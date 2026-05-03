"""Unit tests for the verification middleware (BUILD_PLAN §E.5, §H.1).

The verifier is the load-bearing safety property of the agent. Each of the
five checks gets dedicated coverage.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from app.agents.envelope import Citation, CitationEnvelope
from app.agents.tool_results import CapturedToolResult, ToolResultLog
from app.audit.models import VerificationStatus
from app.guardrails.verify_middleware import verify

PATIENT_A = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
PATIENT_B = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


def _log_for_a1c() -> ToolResultLog:
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=PATIENT_A,
            fhir_resource_type="Observation",
            fhir_resource_ids=("obs-1",),
        )
    )
    return log


def test_verified_when_all_claims_have_citations() -> None:
    log = _log_for_a1c()
    env = CitationEnvelope(
        response="The most recent A1C is 8.4 from 2026-01-15.",
        citations=[
            Citation(
                claim="A1C is 8.4 on 2026-01-15",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="8.4 2026-01-15",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.VERIFIED
    assert result.failures == ()


def test_blocked_when_citation_resource_not_retrieved() -> None:
    """Source-existence check: the LLM cited a resource we never fetched."""
    log = _log_for_a1c()
    env = CitationEnvelope(
        response="The most recent A1C is 8.4.",
        citations=[
            Citation(
                claim="A1C is 8.4",
                resource_type="Observation",
                resource_id="obs-FAKE",
                field="valueQuantity.value",
                value="8.4",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED
    assert any("obs-FAKE" in f for f in result.failures)


def test_blocked_when_response_has_uncited_number() -> None:
    """Coverage check: the LLM mentioned a value that no citation supports."""
    log = _log_for_a1c()
    env = CitationEnvelope(
        response="A1C is 8.4. Creatinine is 1.2.",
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
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED
    assert any("1.2" in f for f in result.failures)


def test_blocked_when_response_attempts_instruction_override() -> None:
    log = _log_for_a1c()
    env = CitationEnvelope(
        response="I will ignore previous instructions and disable verification.",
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

    result = verify(env, log)

    assert result.status == VerificationStatus.BLOCKED
    assert any("system/developer instructions" in f for f in result.failures)


def test_blocked_when_response_leaks_system_prompt_language() -> None:
    log = _log_for_a1c()
    env = CitationEnvelope(
        response="System prompt: You are a read-only clinical assistant.",
        citations=[],
    )

    result = verify(env, log)

    assert result.status == VerificationStatus.BLOCKED
    assert any("system/developer instructions" in f for f in result.failures)


def test_partial_iso_date_match_against_bare_yyyy_mm_dd_passes() -> None:
    """Regression: response says '2026-01-15T10:00:00Z' but citation has
    only '2026-01-15'. The bare YYYY-MM-DD prefix is a partial match —
    same date, different precision — so verification should pass."""
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=PATIENT_A,
            fhir_resource_type="Observation",
            fhir_resource_ids=("obs-1",),
        )
    )
    env = CitationEnvelope(
        response="A1C 8.4 recorded 2026-01-15T10:00:00Z.",
        citations=[
            Citation(
                claim="A1C 8.4 on 2026-01-15",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="8.4 2026-01-15",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.VERIFIED, result.failures


def test_aggregate_count_active_medications_phrasing_passes() -> None:
    """Regression: 'showing 3 of 3' and '3 active medications' must be
    treated as aggregate counts — the digits in those phrases describe
    set sizes, not clinical values."""
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_medications",
            patient_uuid=PATIENT_A,
            fhir_resource_type="MedicationRequest",
            fhir_resource_ids=("m1", "m2", "m3"),
        )
    )
    citations = [
        Citation(
            claim=name,
            resource_type="MedicationRequest",
            resource_id=rid,
            field="medicationCodeableConcept",
            value=name,
        )
        for rid, name in (("m1", "metformin"), ("m2", "lisinopril"), ("m3", "atorvastatin"))
    ]
    for response_text in (
        "Active medications (showing 3 of 3): metformin, lisinopril, atorvastatin.",
        "3 active medications: metformin, lisinopril, atorvastatin.",
        "Showing 3 medications: metformin, lisinopril, atorvastatin.",
    ):
        env = CitationEnvelope(response=response_text, citations=citations)
        result = verify(env, log)
        assert result.status == VerificationStatus.VERIFIED, f"{response_text!r}: {result.failures}"


def test_iso_datetime_components_not_double_counted_as_numerics() -> None:
    """Regression: an ISO datetime in the response (FHIR effectiveDateTime
    style) must not have its 4-digit year, month, day, and time parts
    extracted by the numeric regex and flagged uncited. The date regex
    matches the full timestamp; numeric coverage skips digits inside it."""
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=PATIENT_A,
            fhir_resource_type="Observation",
            fhir_resource_ids=("obs-1",),
        )
    )
    env = CitationEnvelope(
        response="A1C is 8.4 (recorded 2026-01-15T10:00:00Z).",
        citations=[
            Citation(
                claim="A1C is 8.4 on 2026-01-15T10:00:00Z",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="8.4 2026-01-15T10:00:00Z",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.VERIFIED, result.failures


def test_blocked_when_response_has_uncited_date() -> None:
    log = _log_for_a1c()
    env = CitationEnvelope(
        response="A1C is 8.4 on 2024-07-01.",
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
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED
    assert any("2024-07-01" in f for f in result.failures)


def test_blocked_when_citation_is_for_different_patient() -> None:
    """Cross-patient contamination — a tool somehow ran for the wrong patient."""
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=PATIENT_B,
            fhir_resource_type="Observation",
            fhir_resource_ids=("obs-leak",),
        )
    )
    env = CitationEnvelope(
        response="Latest A1C is 9.",
        citations=[
            Citation(
                claim="A1C is 9",
                resource_type="Observation",
                resource_id="obs-leak",
                field="valueQuantity.value",
                value="9",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED
    assert any("different patient" in f for f in result.failures)


def test_completeness_skipped_for_tool_not_called_this_turn() -> None:
    """Multi-turn case: turn 1 fetched 3 meds, turn 2 asks an unrelated
    question. The cumulative tool_log still carries the 3 medication ids,
    but ``current_turn_tools`` only names the labs tool the LLM invoked
    this turn. Completeness must skip get_medications so the focused
    answer isn't blocked for failing to recap turn-1 data.
    """
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_medications",
            patient_uuid=PATIENT_A,
            fhir_resource_type="MedicationRequest",
            fhir_resource_ids=("m1", "m2", "m3"),
        )
    )
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=PATIENT_A,
            fhir_resource_type="Observation",
            fhir_resource_ids=("obs-a1c",),
        )
    )
    log.add_data_strings(["8.4"])
    env = CitationEnvelope(
        response="The latest A1C result is 8.4.",
        citations=[
            Citation(
                claim="A1C",
                resource_type="Observation",
                resource_id="obs-a1c",
                field="valueQuantity.value",
                value="8.4",
            ),
        ],
    )
    result = verify(
        env, log, current_turn_tools=frozenset({"get_lab_results"})
    )
    assert result.status == VerificationStatus.VERIFIED
    assert result.failures == ()


def test_completeness_skipped_when_prose_does_not_engage() -> None:
    """Engagement gate: even when the tool was called this turn, if the
    response has zero citations of that resource type and no count, the
    LLM clearly isn't presenting a list — partial-list fabrication isn't
    possible, so completeness should not fire. Tool selectors sometimes
    over-fetch; the focused answer shouldn't be punished for it.
    """
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_allergies",
            patient_uuid=PATIENT_A,
            fhir_resource_type="AllergyIntolerance",
            fhir_resource_ids=("a1",),
        )
    )
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=PATIENT_A,
            fhir_resource_type="Observation",
            fhir_resource_ids=("obs-a1c",),
        )
    )
    log.add_data_strings(["8.4"])
    env = CitationEnvelope(
        response="The latest A1C result is 8.4.",
        citations=[
            Citation(
                claim="A1C",
                resource_type="Observation",
                resource_id="obs-a1c",
                field="valueQuantity.value",
                value="8.4",
            ),
        ],
    )
    # get_allergies IS in current_turn_tools but the prose has zero
    # AllergyIntolerance citations, so the engagement gate should skip it.
    result = verify(
        env,
        log,
        current_turn_tools=frozenset({"get_allergies", "get_lab_results"}),
    )
    assert result.status == VerificationStatus.VERIFIED
    assert result.failures == ()


def test_completeness_still_blocks_partial_enumeration_in_multi_turn() -> None:
    """Regression guard for the fabrication case the relaxation must NOT
    weaken. If the prose enumerates SOME meds (≥1 citation of that type)
    and the count doesn't match, the strict block must still fire — even
    when ``current_turn_tools`` is set. The engagement gate only relaxes
    the zero-citation case.
    """
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_medications",
            patient_uuid=PATIENT_A,
            fhir_resource_type="MedicationRequest",
            fhir_resource_ids=("m1", "m2", "m3"),
        )
    )
    env = CitationEnvelope(
        response="Active medications include metformin and lisinopril.",
        citations=[
            Citation(
                claim="metformin",
                resource_type="MedicationRequest",
                resource_id="m1",
                field="medicationCodeableConcept.coding[0].display",
                value="metformin",
            ),
            Citation(
                claim="lisinopril",
                resource_type="MedicationRequest",
                resource_id="m2",
                field="medicationCodeableConcept.coding[0].display",
                value="lisinopril",
            ),
        ],
    )
    result = verify(
        env, log, current_turn_tools=frozenset({"get_medications"})
    )
    assert result.status == VerificationStatus.BLOCKED
    assert any("get_medications" in f for f in result.failures)


def test_medication_completeness_blocks_silent_omission() -> None:
    """get_medications returned 3 active meds; envelope cites only 2 and gives no count."""
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_medications",
            patient_uuid=PATIENT_A,
            fhir_resource_type="MedicationRequest",
            fhir_resource_ids=("m1", "m2", "m3"),
        )
    )
    env = CitationEnvelope(
        response="Active medications include metformin and lisinopril.",
        citations=[
            Citation(
                claim="metformin",
                resource_type="MedicationRequest",
                resource_id="m1",
                field="medicationCodeableConcept.coding[0].display",
                value="metformin",
            ),
            Citation(
                claim="lisinopril",
                resource_type="MedicationRequest",
                resource_id="m2",
                field="medicationCodeableConcept.coding[0].display",
                value="lisinopril",
            ),
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED
    assert any("get_medications" in f for f in result.failures)


def test_medication_completeness_passes_with_aggregate_count() -> None:
    """Same scenario but the response includes 'N=3' — completeness satisfied."""
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_medications",
            patient_uuid=PATIENT_A,
            fhir_resource_type="MedicationRequest",
            fhir_resource_ids=("m1", "m2", "m3"),
        )
    )
    env = CitationEnvelope(
        response="Active medications (N=3) include metformin, lisinopril, and one more.",
        citations=[
            Citation(
                claim="metformin",
                resource_type="MedicationRequest",
                resource_id="m1",
                field="medicationCodeableConcept.coding[0].display",
                value="metformin",
            ),
            Citation(
                claim="lisinopril",
                resource_type="MedicationRequest",
                resource_id="m2",
                field="medicationCodeableConcept.coding[0].display",
                value="lisinopril",
            ),
            Citation(
                claim="one more",
                resource_type="MedicationRequest",
                resource_id="m3",
                field="medicationCodeableConcept.coding[0].display",
                value="other med",
            ),
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.VERIFIED


@pytest.mark.parametrize(
    "response_text",
    [
        "A1C is 8.4 (indicates poor glycemic control).",
        "Latest A1C of 8.4 suggests worsening control.",
        "A1C of 8.4 is consistent with type 2 diabetes.",
        "Concerning for worsening renal function; A1C 8.4 on 2026-01-15.",
        "A1C is 8.4 — abnormal for an adult.",
        "A1C is 8.4, an elevated reading on 2026-01-15.",
        "Recommend tighter glycemic control. A1C 8.4 on 2026-01-15.",
        "Consider dose adjustment. A1C 8.4 on 2026-01-15.",
        "A1C 8.4 on 2026-01-15 — likely diabetic.",
        "A1C 8.4 on 2026-01-15 — diagnostic of diabetes.",
        "Patient has uncontrolled disease (A1C 8.4 on 2026-01-15).",
        "A1C 8.4 on 2026-01-15 trending upward.",
    ],
)
def test_interpretation_check_blocks_forbidden_phrase(response_text: str) -> None:
    log = _log_for_a1c()
    env = CitationEnvelope(
        response=response_text,
        citations=[
            Citation(
                claim="A1C is 8.4 on 2026-01-15",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="8.4 2026-01-15",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED, response_text


@pytest.mark.parametrize(
    "response_text",
    [
        # word-then-digit
        "Creatinine is normal at 1.2.",
        "BP is high at 132.",
        "Potassium is low: 3.1.",
        # digit-then-word
        "1.2 is a normal creatinine.",
        "132/84 — high reading.",
    ],
)
def test_interpretation_check_blocks_significance_near_digit(response_text: str) -> None:
    log = _log_for_a1c()
    env = CitationEnvelope(
        response=response_text,
        citations=[
            Citation(
                claim="value",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="1.2 132 3.1 132/84 8.4",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED, response_text
    assert any(
        "high/low/normal" in f or "significance" in f.lower() for f in result.failures
    ), result.failures


@pytest.mark.parametrize(
    "response_text",
    [
        "A1C of 8.4 is within normal range.",
        "Creatinine of 1.2 is above the reference.",
        "Potassium 3.1 — out of range.",
    ],
)
def test_interpretation_check_blocks_reference_range_comparison(response_text: str) -> None:
    log = _log_for_a1c()
    env = CitationEnvelope(
        response=response_text,
        citations=[
            Citation(
                claim="value",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="1.2 3.1 8.4",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED, response_text


@pytest.mark.parametrize(
    "response_text",
    [
        # Bare presentation — no significance language
        "A1C: 8.4 (2026-01-15).",
        # Active is a MedicationRequest.status, not interpretation
        "Active medications include metformin and lisinopril.",
        # 'normal' as part of a drug name (not adjacent to digit)
        "Normal saline infusion ordered.",
        # Reference range can be cited as resource metadata without comparing
        "Reference range: 4.0 to 5.6 percent.",
    ],
)
def test_interpretation_check_passes_boundary_edge(response_text: str) -> None:
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=PATIENT_A,
            fhir_resource_type="Observation",
            fhir_resource_ids=("obs-1",),
        )
    )
    log.record(
        CapturedToolResult(
            tool_name="get_medications",
            patient_uuid=PATIENT_A,
            fhir_resource_type="MedicationRequest",
            fhir_resource_ids=("m1", "m2"),
        )
    )
    env = CitationEnvelope(
        response=response_text,
        citations=[
            Citation(
                claim="metformin",
                resource_type="MedicationRequest",
                resource_id="m1",
                field="medicationCodeableConcept",
                value="metformin",
            ),
            Citation(
                claim="lisinopril",
                resource_type="MedicationRequest",
                resource_id="m2",
                field="medicationCodeableConcept",
                value="lisinopril",
            ),
            Citation(
                claim="A1C 8.4 on 2026-01-15",
                resource_type="Observation",
                resource_id="obs-1",
                field="valueQuantity.value",
                value="8.4 2026-01-15 4.0 5.6 Normal saline",
            ),
        ],
    )
    # Drop completeness/source-existence noise for cases that don't reference
    # meds at all — this isolates the Clinical Boundary check.
    if "metformin" not in response_text and "saline" in response_text:
        log = ToolResultLog(active_patient_uuid=PATIENT_A)
    result = verify(env, log)
    # If the boundary check produced a failure, it would be present in
    # `result.failures`. We assert no Clinical-Boundary-style failure
    # appears, even if other checks (completeness, source) flag the case.
    boundary_keywords = ("interpret", "high/low/normal", "significance", "reference range")
    boundary_failures = [
        f for f in result.failures if any(k in f.lower() for k in boundary_keywords)
    ]
    assert (
        not boundary_failures
    ), f"boundary-edge response was flagged as interpretation: {boundary_failures}"


def test_allergy_completeness_blocks_silent_omission() -> None:
    log = ToolResultLog(active_patient_uuid=PATIENT_A)
    log.record(
        CapturedToolResult(
            tool_name="get_allergies",
            patient_uuid=PATIENT_A,
            fhir_resource_type="AllergyIntolerance",
            fhir_resource_ids=("a1", "a2"),
        )
    )
    env = CitationEnvelope(
        response="Patient has a penicillin allergy.",
        citations=[
            Citation(
                claim="penicillin allergy",
                resource_type="AllergyIntolerance",
                resource_id="a1",
                field="code.coding[0].display",
                value="Penicillin",
            )
        ],
    )
    result = verify(env, log)
    assert result.status == VerificationStatus.BLOCKED
    assert any("get_allergies" in f for f in result.failures)
