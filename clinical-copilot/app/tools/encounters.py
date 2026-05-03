"""get_encounters — recent FHIR Encounter resources for patient context."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError

from ._audit_helpers import Stopwatch, emit_tool_call
from .fhir_client import FHIRClient


class EncounterEntry(TypedDict):
    id: str
    status: str | None
    class_display: str | None
    period_start: str | None
    reason: str | None


def _first_text(blocks: list[dict[str, Any]]) -> str | None:
    if not blocks:
        return None
    first = blocks[0]
    text = first.get("text")
    if text:
        return str(text)
    coding = (first.get("coding") or [{}])[0]
    return str(coding.get("display") or coding.get("code") or "") or None


async def get_encounters(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[EncounterEntry]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_encounters",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    bundle = await fhir_client.search(
        "Encounter",
        {"patient": str(patient_uuid), "_sort": "-date"},
        token=token,
    )
    encounters: list[EncounterEntry] = []
    for entry in bundle.get("entry") or []:
        resource = entry.get("resource") or {}
        class_block = resource.get("class") or {}
        encounters.append(
            EncounterEntry(
                id=str(resource.get("id", "")),
                status=resource.get("status"),
                class_display=class_block.get("display") or class_block.get("code"),
                period_start=(resource.get("period") or {}).get("start"),
                reason=_first_text(resource.get("reasonCode") or []),
            )
        )

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_encounters",
        patient_uuid=patient_uuid,
        fhir_resource_type="Encounter",
        fhir_resource_ids=tuple(e["id"] for e in encounters if e["id"]),
        resource_count=len(encounters),
        latency_ms=timer.elapsed_ms(),
    )
    return encounters
