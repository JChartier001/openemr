"""get_medications — active medications via FHIR MedicationRequest?status=active.

Per ARCHITECTURE.md §6 / AUDIT.md §3.3, OpenEMR maps prescriptions with end_date
to FHIR ``completed``. This tool returns only the default active set; historical
or completed medications require a separate explicit lookup (Final scope).
"""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError

from ._audit_helpers import Stopwatch, emit_tool_call
from .fhir_client import FHIRClient


class ActiveMedication(TypedDict):
    id: str
    medication: str
    status: str
    authored_on: str | None
    dosage: str | None


def _medication_label(resource: dict[str, Any]) -> str:
    if "medicationCodeableConcept" in resource:
        cc = resource["medicationCodeableConcept"]
        coding = (cc.get("coding") or [{}])[0]
        return str(coding.get("display") or cc.get("text") or coding.get("code") or "")
    if "medicationReference" in resource:
        return str(resource["medicationReference"].get("display") or "")
    return ""


def _dosage_text(resource: dict[str, Any]) -> str | None:
    instructions = resource.get("dosageInstruction") or []
    if not instructions:
        return None
    text = instructions[0].get("text")
    return str(text) if text else None


async def get_medications(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[ActiveMedication]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_medications",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    bundle = await fhir_client.search(
        "MedicationRequest",
        {"patient": str(patient_uuid), "status": "active"},
        token=token,
    )
    entries = bundle.get("entry") or []
    meds: list[ActiveMedication] = []
    for entry in entries:
        resource = entry.get("resource") or {}
        meds.append(
            ActiveMedication(
                id=str(resource.get("id", "")),
                medication=_medication_label(resource),
                status=str(resource.get("status", "")),
                authored_on=resource.get("authoredOn"),
                dosage=_dosage_text(resource),
            )
        )

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_medications",
        patient_uuid=patient_uuid,
        fhir_resource_type="MedicationRequest",
        fhir_resource_ids=tuple(m["id"] for m in meds if m["id"]),
        resource_count=len(meds),
        latency_ms=timer.elapsed_ms(),
    )
    return meds
