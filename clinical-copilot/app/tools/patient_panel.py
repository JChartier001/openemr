"""get_patient_panel — every patient assigned to the authenticated physician
via patient_data.providerID.
"""

from __future__ import annotations

from typing import TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger

from ._audit_helpers import Stopwatch, emit_tool_call


class PanelEntry(TypedDict):
    pid: int
    patient_uuid: UUID


async def get_patient_panel(
    *,
    physician_id: int,
    pool: aiomysql.Pool,
    audit_logger: AuditLogger,
    request_id: UUID,
) -> list[PanelEntry]:
    timer = Stopwatch()
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT pid, uuid FROM patient_data WHERE providerID = %s ORDER BY pid",
            (physician_id,),
        )
        rows = await cur.fetchall()

    panel: list[PanelEntry] = []
    for pid, uuid_bytes in rows:
        if uuid_bytes is None:
            continue
        panel.append(PanelEntry(pid=int(pid), patient_uuid=UUID(bytes=bytes(uuid_bytes))))

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_patient_panel",
        resource_count=len(panel),
        latency_ms=timer.elapsed_ms(),
    )
    return panel
