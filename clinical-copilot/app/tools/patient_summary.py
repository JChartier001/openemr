"""get_patient_summary — FHIR Patient/{uuid} demographics."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError

from ._audit_helpers import Stopwatch, emit_tool_call
from .fhir_client import FHIRClient


class PatientSummary(TypedDict):
    id: str
    name: str
    birth_date: str | None
    gender: str | None


def _format_name(resource: dict[str, Any]) -> str:
    names = resource.get("name", [])
    if not names:
        return ""
    primary = names[0]
    given = " ".join(primary.get("given", []) or [])
    family = primary.get("family", "") or ""
    return f"{given} {family}".strip()


async def get_patient_summary(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> PatientSummary:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_patient_summary",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    resource = await fhir_client.read("Patient", str(patient_uuid), token=token)

    summary = PatientSummary(
        id=str(resource.get("id", str(patient_uuid))),
        name=_format_name(resource),
        birth_date=resource.get("birthDate"),
        gender=resource.get("gender"),
    )

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_patient_summary",
        patient_uuid=patient_uuid,
        fhir_resource_type="Patient",
        fhir_resource_ids=(summary["id"],),
        resource_count=1,
        latency_ms=timer.elapsed_ms(),
    )
    return summary
