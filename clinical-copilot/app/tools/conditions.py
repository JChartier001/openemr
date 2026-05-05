"""get_conditions — FHIR Condition?patient={uuid}."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError

from ._audit_helpers import Stopwatch, emit_tool_call
from .fhir_client import FHIRClient


class ConditionEntry(TypedDict):
    id: str
    display: str
    clinical_status: str | None
    onset_date: str | None


def _coding_display(block: dict[str, Any] | None) -> str:
    if not block:
        return ""
    coding = (block.get("coding") or [{}])[0]
    return str(coding.get("display") or block.get("text") or coding.get("code") or "")


async def get_conditions(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[ConditionEntry]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_conditions",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    bundle = await fhir_client.search("Condition", {"patient": str(patient_uuid)}, token=token)
    conditions: list[ConditionEntry] = []
    for entry in bundle.get("entry") or []:
        resource = entry.get("resource") or {}
        conditions.append(
            ConditionEntry(
                id=str(resource.get("id", "")),
                display=_coding_display(resource.get("code")),
                clinical_status=_coding_display(resource.get("clinicalStatus")) or None,
                onset_date=resource.get("onsetDateTime") or resource.get("recordedDate"),
            )
        )

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_conditions",
        patient_uuid=patient_uuid,
        fhir_resource_type="Condition",
        fhir_resource_ids=tuple(c["id"] for c in conditions if c["id"]),
        resource_count=len(conditions),
        latency_ms=timer.elapsed_ms(),
    )
    return conditions
