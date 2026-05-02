"""get_appointments — today's schedule for the authenticated physician.

DB-backed (FHIR Appointment doesn't expose provider search per AUDIT.md §1.8).
Scope is the physician's own schedule, so no per-patient authorization check;
the read-only user is the only authorization boundary.
"""

from __future__ import annotations

from typing import TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import INVALID_APPOINTMENT_STATUSES, today_in_openemr_tz

from ._audit_helpers import Stopwatch, emit_tool_call


class Appointment(TypedDict):
    pc_eid: int
    pc_pid: int | None
    start_time: str
    visit_reason: str | None
    status: str | None


async def get_appointments(
    *,
    physician_id: int,
    pool: aiomysql.Pool,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[Appointment]:
    timer = Stopwatch()
    today = today_in_openemr_tz(openemr_tz)

    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT pc_eid, pc_pid, pc_startTime, pc_hometext, pc_apptstatus "
            "FROM openemr_postcalendar_events "
            "WHERE pc_aid = %s AND pc_eventDate = %s "
            "AND pc_pid IS NOT NULL AND pc_pid != '' "
            "AND (pc_apptstatus IS NULL OR LOWER(pc_apptstatus) NOT IN "
            "(%s, %s, %s, %s, %s)) "
            "ORDER BY pc_startTime ASC",
            (str(physician_id), today, *INVALID_APPOINTMENT_STATUSES),
        )
        rows = await cur.fetchall()

    appointments: list[Appointment] = [
        Appointment(
            pc_eid=int(r[0]),
            pc_pid=int(r[1]) if r[1] is not None and str(r[1]).strip() else None,
            start_time=str(r[2]) if r[2] is not None else "",
            visit_reason=str(r[3]) if r[3] else None,
            status=str(r[4]) if r[4] else None,
        )
        for r in rows
    ]

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_appointments",
        resource_count=len(appointments),
        latency_ms=timer.elapsed_ms(),
    )
    return appointments
