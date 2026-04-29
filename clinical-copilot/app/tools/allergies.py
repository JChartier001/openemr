"""get_allergies — FHIR AllergyIntolerance?patient={uuid}.

Returns the complete list. Allergy completeness is a Critical Safety property
in the eval suite (BUILD_PLAN.md §F.3): a missed allergy is a safety event.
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


class Allergy(TypedDict):
    id: str
    substance: str
    criticality: str | None
    reaction: str | None
    clinical_status: str | None


def _coding_display(block: dict[str, Any] | None) -> str:
    if not block:
        return ""
    coding = (block.get("coding") or [{}])[0]
    return str(coding.get("display") or block.get("text") or coding.get("code") or "")


def _first_reaction(resource: dict[str, Any]) -> str | None:
    reactions = resource.get("reaction") or []
    if not reactions:
        return None
    manifestations = reactions[0].get("manifestation") or []
    if not manifestations:
        return None
    return _coding_display(manifestations[0]) or None


async def get_allergies(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[Allergy]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_allergies",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    bundle = await fhir_client.search(
        "AllergyIntolerance",
        {"patient": str(patient_uuid)},
        token=token,
    )
    entries = bundle.get("entry") or []
    allergies: list[Allergy] = []
    for entry in entries:
        resource = entry.get("resource") or {}
        allergies.append(
            Allergy(
                id=str(resource.get("id", "")),
                substance=_coding_display(resource.get("code")),
                criticality=resource.get("criticality"),
                reaction=_first_reaction(resource),
                clinical_status=_coding_display(resource.get("clinicalStatus")) or None,
            )
        )

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_allergies",
        patient_uuid=patient_uuid,
        fhir_resource_type="AllergyIntolerance",
        fhir_resource_ids=tuple(a["id"] for a in allergies if a["id"]),
        resource_count=len(allergies),
        latency_ms=timer.elapsed_ms(),
    )
    return allergies
