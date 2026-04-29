"""Unit tests for AuditEvent serialization."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from app.audit.models import AuditEvent, EventType, VerificationStatus


def _sample_event() -> AuditEvent:
    return AuditEvent(
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        event_type=EventType.TOOL_CALL,
        physician_id=6,
        patient_uuid=UUID("a1a5e99e-d878-44c4-af84-202852020ba4"),
        query_text="What are the active medications?",
        tool_name="get_medications",
        fhir_resource_type="MedicationRequest",
        fhir_resource_ids=("med-1", "med-2"),
        resource_count=2,
        verification_status=VerificationStatus.VERIFIED,
        latency_ms=512,
        token_input=200,
        token_output=80,
        cost_usd=Decimal("0.0014"),
    )


def test_to_db_params_keys_match_audit_init_sql() -> None:
    """Param dict keys must match the audit_events column list (BUILD_PLAN §C audit schema)."""
    params = _sample_event().to_db_params()
    expected = {
        "request_id",
        "event_type",
        "physician_id",
        "patient_uuid",
        "query_text",
        "tool_name",
        "fhir_resource_type",
        "fhir_resource_ids",
        "resource_count",
        "response_text",
        "verification_status",
        "latency_ms",
        "token_input",
        "token_output",
        "cost_usd",
        "failure_reason",
    }
    assert set(params.keys()) == expected


def test_to_db_params_uses_string_for_enums() -> None:
    params = _sample_event().to_db_params()
    assert params["event_type"] == "tool_call"
    assert params["verification_status"] == "verified"


def test_to_db_params_resource_ids_is_list_for_postgres_array() -> None:
    """asyncpg expects a Python list for TEXT[] columns, not tuple."""
    params = _sample_event().to_db_params()
    assert params["fhir_resource_ids"] == ["med-1", "med-2"]
    assert isinstance(params["fhir_resource_ids"], list)


def test_json_round_trip_preserves_all_fields() -> None:
    original = _sample_event()
    rebuilt = AuditEvent.from_json(original.to_json())
    # enqueued_at differs (None vs None) but compare=False, so equality holds
    assert rebuilt == original
    assert rebuilt.cost_usd == Decimal("0.0014")


def test_minimal_event_serializes() -> None:
    event = AuditEvent(
        request_id=UUID("22222222-2222-2222-2222-222222222222"),
        event_type=EventType.REQUEST_STARTED,
        physician_id=1,
    )
    rebuilt = AuditEvent.from_json(event.to_json())
    assert rebuilt == event
    assert rebuilt.patient_uuid is None
    assert rebuilt.fhir_resource_ids is None
