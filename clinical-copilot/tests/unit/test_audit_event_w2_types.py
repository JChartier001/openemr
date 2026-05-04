"""Unit tests for the Week 2 event-type additions to AuditEvent.

Per W2_ARCHITECTURE.md §9.2 the audit-event taxonomy gains eight new event
types. Mirror sql/audit_event_types.sql; serialize/round-trip cleanly via
the existing AuditEvent JSON helpers.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest

from app.audit.models import AuditEvent, EventType

WEEK2_EVENT_TYPES = (
    EventType.SUPERVISOR_ROUTE,
    EventType.EXTRACTION_CREATED,
    EventType.EXTRACTION_REPLACED,
    EventType.EXTRACTION_FAILED,
    EventType.RAG_RETRIEVED,
    EventType.RAG_RERANKER_DEGRADED,
    EventType.UNSUPPORTED_FORMAT,
    EventType.EXTRACTION_HIGH_COST,
)

# Mirrors the CHECK constraint in sql/audit_event_types.sql exactly.
SQL_ALLOWED_EVENT_TYPES = {
    # Week 1
    "request_started",
    "tool_call",
    "request_completed",
    "request_failed",
    # Week 2
    "supervisor_route",
    "extraction_created",
    "extraction_replaced",
    "extraction_failed",
    "rag_retrieved",
    "rag_reranker_degraded",
    "unsupported_format",
    "extraction_high_cost",
}


def test_python_enum_matches_sql_constraint() -> None:
    """Every Python EventType must be allowed by the SQL CHECK constraint.

    Catches the case where someone adds a Python enum value but forgets to
    extend sql/audit_event_types.sql (or vice versa).
    """
    python_values = {e.value for e in EventType}
    assert python_values == SQL_ALLOWED_EVENT_TYPES, (
        f"Python EventType and SQL CHECK constraint diverged.\n"
        f"In Python only: {python_values - SQL_ALLOWED_EVENT_TYPES}\n"
        f"In SQL only:    {SQL_ALLOWED_EVENT_TYPES - python_values}"
    )


@pytest.mark.parametrize("event_type", WEEK2_EVENT_TYPES)
def test_w2_event_type_round_trip_json(event_type: EventType) -> None:
    """Each new W2 event type round-trips through to_json/from_json."""
    original = AuditEvent(
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        event_type=event_type,
        physician_id=6,
    )
    payload = original.to_json()
    restored = AuditEvent.from_json(payload)
    assert restored.event_type == event_type
    assert restored == original


@pytest.mark.parametrize("event_type", WEEK2_EVENT_TYPES)
def test_w2_event_type_to_db_params(event_type: EventType) -> None:
    """Each new W2 event type produces a DB params dict with the string value."""
    event = AuditEvent(
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        event_type=event_type,
        physician_id=6,
    )
    params = event.to_db_params()
    assert params["event_type"] == event_type.value


def test_supervisor_route_with_rationale() -> None:
    """Per §9.2 a SUPERVISOR_ROUTE event carries from/to/rationale; we
    use the existing query_text and tool_name fields to pack that info
    until/unless the audit schema gets dedicated columns.
    """
    event = AuditEvent(
        request_id=UUID("22222222-2222-2222-2222-222222222222"),
        event_type=EventType.SUPERVISOR_ROUTE,
        physician_id=6,
        query_text="open-ended question + 2 unread documents → extract before answering",
        tool_name="intake-extractor",
        latency_ms=42,
    )
    params = event.to_db_params()
    assert params["event_type"] == "supervisor_route"
    assert params["tool_name"] == "intake-extractor"


def test_extraction_high_cost_with_cost_field() -> None:
    """EXTRACTION_HIGH_COST fires when a single VLM call exceeds the
    configurable per-doc warning threshold (W2_BUILD_PLAN open decision #3).
    """
    event = AuditEvent(
        request_id=UUID("33333333-3333-3333-3333-333333333333"),
        event_type=EventType.EXTRACTION_HIGH_COST,
        physician_id=6,
        cost_usd=Decimal("0.18"),
    )
    params = event.to_db_params()
    assert params["event_type"] == "extraction_high_cost"
    assert params["cost_usd"] == Decimal("0.18")
