"""Shared helpers for tool audit emission.

Every tool writes a ``tool_call`` audit event after running, regardless of
success or failure. BUILD_PLAN.md §D.2: "Every tool calls is_authorized(...)
before issuing the request and writes an audit event for every call."
"""

from __future__ import annotations

from time import monotonic
from uuid import UUID

from app.audit.logger import AuditLogger
from app.audit.models import AuditEvent, EventType


class Stopwatch:
    """Tiny monotonic timer for latency_ms in audit events."""

    def __init__(self) -> None:
        self._start = monotonic()

    def elapsed_ms(self) -> int:
        return int((monotonic() - self._start) * 1000)


async def emit_tool_call(
    *,
    audit_logger: AuditLogger,
    request_id: UUID,
    physician_id: int,
    tool_name: str,
    patient_uuid: UUID | None = None,
    fhir_resource_type: str | None = None,
    fhir_resource_ids: tuple[str, ...] | None = None,
    resource_count: int | None = None,
    latency_ms: int | None = None,
    failure_reason: str | None = None,
) -> None:
    await audit_logger.log(
        AuditEvent(
            request_id=request_id,
            event_type=EventType.TOOL_CALL,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            tool_name=tool_name,
            fhir_resource_type=fhir_resource_type,
            fhir_resource_ids=fhir_resource_ids,
            resource_count=resource_count,
            latency_ms=latency_ms,
            failure_reason=failure_reason,
        )
    )
