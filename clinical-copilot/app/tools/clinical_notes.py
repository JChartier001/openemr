"""get_clinical_notes — FHIR DocumentReference context without note bodies."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError

from ._audit_helpers import Stopwatch, emit_tool_call
from .fhir_client import FHIRClient


class ClinicalNoteEntry(TypedDict):
    id: str
    date: str | None
    type_display: str | None
    description: str | None


def _display(block: dict[str, Any] | None) -> str | None:
    if not block:
        return None
    coding = (block.get("coding") or [{}])[0]
    return str(coding.get("display") or block.get("text") or coding.get("code") or "") or None


async def get_clinical_notes(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[ClinicalNoteEntry]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_clinical_notes",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    bundle = await fhir_client.search(
        "DocumentReference",
        {"patient": str(patient_uuid), "_sort": "-date"},
        token=token,
    )
    notes: list[ClinicalNoteEntry] = []
    for entry in bundle.get("entry") or []:
        resource = entry.get("resource") or {}
        notes.append(
            ClinicalNoteEntry(
                id=str(resource.get("id", "")),
                date=resource.get("date"),
                type_display=_display(resource.get("type")),
                description=resource.get("description"),
            )
        )

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_clinical_notes",
        patient_uuid=patient_uuid,
        fhir_resource_type="DocumentReference",
        fhir_resource_ids=tuple(n["id"] for n in notes if n["id"]),
        resource_count=len(notes),
        latency_ms=timer.elapsed_ms(),
    )
    return notes
