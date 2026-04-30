"""get_vitals — FHIR Observation?category=vital-signs&_sort=-date."""

from __future__ import annotations

from uuid import UUID

import aiomysql

from app.audit.logger import AuditLogger
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError

from ._audit_helpers import Stopwatch, emit_tool_call
from ._observation_helpers import ObservationEntry, extract_observations
from .fhir_client import FHIRClient


async def get_vitals(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[ObservationEntry]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_vitals",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    bundle = await fhir_client.search(
        "Observation",
        {
            "patient": str(patient_uuid),
            "category": "vital-signs",
            "_sort": "-date",
        },
        token=token,
    )
    vitals = extract_observations(bundle)

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_vitals",
        patient_uuid=patient_uuid,
        fhir_resource_type="Observation",
        fhir_resource_ids=tuple(v["id"] for v in vitals if v["id"]),
        resource_count=len(vitals),
        latency_ms=timer.elapsed_ms(),
    )
    return vitals
