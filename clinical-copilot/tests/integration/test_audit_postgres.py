"""Phase C integration test — write an audit event to live Postgres + read it back."""

from __future__ import annotations

import asyncio
import os
from decimal import Decimal
from uuid import uuid4

import asyncpg
import pytest

from app.audit.models import AuditEvent, EventType, VerificationStatus
from app.audit.postgres import insert_audit_event

pytestmark = pytest.mark.integration


def _dsn() -> str:
    return os.environ.get(
        "COPILOT_POSTGRES_DSN",
        "postgres://copilot:copilot_dev_password@postgres:5432/copilot_audit",
    )


def test_insert_and_read_back() -> None:
    request_id = uuid4()
    event = AuditEvent(
        request_id=request_id,
        event_type=EventType.TOOL_CALL,
        physician_id=6,
        tool_name="get_medications",
        fhir_resource_type="MedicationRequest",
        fhir_resource_ids=("a", "b", "c"),
        resource_count=3,
        verification_status=VerificationStatus.VERIFIED,
        latency_ms=420,
        token_input=100,
        token_output=42,
        cost_usd=Decimal("0.0007"),
    )

    async def _run() -> tuple[str, str, list[str], int]:
        conn = await asyncpg.connect(_dsn())
        try:
            await insert_audit_event(event, conn=conn)
            row = await conn.fetchrow(
                "SELECT event_type, tool_name, fhir_resource_ids, resource_count "
                "FROM audit_events WHERE request_id = $1",
                request_id,
            )
        finally:
            await conn.close()
        assert row is not None
        return (
            row["event_type"],
            row["tool_name"],
            list(row["fhir_resource_ids"]),
            row["resource_count"],
        )

    event_type, tool_name, ids, count = asyncio.run(_run())
    assert event_type == "tool_call"
    assert tool_name == "get_medications"
    assert ids == ["a", "b", "c"]
    assert count == 3
