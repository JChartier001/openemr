"""get_immunizations -- patient immunization records via FHIR Immunization."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, TypedDict
from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError

from ._audit_helpers import Stopwatch, emit_tool_call
from .fhir_client import FHIRClient


class ImmunizationEntry(TypedDict):
    id: str
    vaccine: str
    cvx_code: str | None
    status: str
    administered_on: str | None


async def get_immunizations(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[ImmunizationEntry]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_immunizations",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    bundle = await fhir_client.search(
        "Immunization",
        {"patient": str(patient_uuid)},
        token=token,
    )
    immunizations = [
        _resource_to_immunization(entry.get("resource") or {})
        for entry in (bundle.get("entry") or [])
    ]

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_immunizations",
        patient_uuid=patient_uuid,
        fhir_resource_type="Immunization",
        fhir_resource_ids=tuple(i["id"] for i in immunizations if i["id"]),
        resource_count=len(immunizations),
        latency_ms=timer.elapsed_ms(),
    )
    return immunizations


def _resource_to_immunization(resource: dict[str, Any]) -> ImmunizationEntry:
    coding = _first_coding(resource.get("vaccineCode"))
    return ImmunizationEntry(
        id=str(resource.get("id", "")),
        vaccine=_vaccine_label(resource, coding),
        cvx_code=_clean(coding.get("code")),
        status=str(resource.get("status", "")),
        administered_on=_date_str(
            resource.get("occurrenceDateTime") or resource.get("occurrenceString")
        ),
    )


def _vaccine_label(resource: dict[str, Any], coding: dict[str, Any]) -> str:
    vaccine_code = resource.get("vaccineCode") or {}
    return str(
        coding.get("display")
        or vaccine_code.get("text")
        or coding.get("code")
        or "Immunization"
    )


def _first_coding(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    coding = value.get("coding") or []
    if not coding:
        return {}
    first = coding[0]
    return first if isinstance(first, dict) else {}


def _date_str(value: object) -> str | None:
    if isinstance(value, datetime | date):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    if value is None:
        return None
    text = str(value)
    return text[:10] if len(text) >= 10 else text


def _clean(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None
