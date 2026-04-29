"""Unit tests for the verification middleware (BUILD_PLAN §E.5).

The verifier is the load-bearing safety property of the agent. Each of the
four checks gets dedicated coverage.
"""

from __future__ import annotations

from uuid import UUID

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
