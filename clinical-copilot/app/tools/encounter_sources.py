"""Read-only source bundle for encounter draft and close-check helpers."""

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


class EncounterDraftSources(TypedDict):
    encounter: dict[str, Any] | None
    soap_notes: list[dict[str, Any]]
    clinical_notes: list[dict[str, Any]]
    vitals: list[dict[str, Any]]
    orders: list[dict[str, Any]]
    missing_sections: list[str]


async def get_encounter_draft_sources(
    *,
    physician_id: int,
    patient_uuid: UUID,
    encounter_id: int | None,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> EncounterDraftSources:
    _ = (fhir_client, token)
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await _emit_failure(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    if encounter_id is None:
        sources = _empty_sources(["current_encounter"])
    else:
        pid = await _resolve_patient_pid(patient_uuid, pool=pool)
        if pid is None:
            raise NotAuthorizedError(f"patient {patient_uuid} not found")
        encounter = await _query_encounter(pid, encounter_id, pool=pool)
        if encounter is None:
            raise NotAuthorizedError(
                f"encounter {encounter_id} not found for patient {patient_uuid}"
            )
        soap_notes = await _query_soap_notes(pid, encounter_id, pool=pool)
        clinical_notes = await _query_clinical_notes(pid, encounter_id, pool=pool)
        vitals = await _query_vitals(pid, encounter_id, pool=pool)
        orders = await _query_orders(pid, encounter_id, pool=pool)
        sources = EncounterDraftSources(
            encounter=encounter,
            soap_notes=soap_notes,
            clinical_notes=clinical_notes,
            vitals=vitals,
            orders=orders,
            missing_sections=_missing_sections(
                encounter=encounter,
                soap_notes=soap_notes,
                clinical_notes=clinical_notes,
                vitals=vitals,
                orders=orders,
            ),
        )

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_encounter_draft_sources",
        patient_uuid=patient_uuid,
        fhir_resource_type="Encounter",
        fhir_resource_ids=tuple(
            [str(encounter_id)] if encounter_id is not None and sources["encounter"] else []
        ),
        resource_count=1 if sources["encounter"] else 0,
        latency_ms=timer.elapsed_ms(),
    )
    return sources


def _empty_sources(missing_sections: list[str]) -> EncounterDraftSources:
    return EncounterDraftSources(
        encounter=None,
        soap_notes=[],
        clinical_notes=[],
        vitals=[],
        orders=[],
        missing_sections=missing_sections,
    )


async def _resolve_patient_pid(patient_uuid: UUID, *, pool: aiomysql.Pool) -> int | None:
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute("SELECT pid FROM patient_data WHERE uuid = %s", (patient_uuid.bytes,))
        row = await cur.fetchone()
    return int(row[0]) if row is not None else None


async def _query_encounter(
    pid: int,
    encounter_id: int,
    *,
    pool: aiomysql.Pool,
) -> dict[str, Any] | None:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT id, encounter, date, reason, class_code "
            "FROM form_encounter WHERE pid = %s AND encounter = %s LIMIT 1",
            (pid, encounter_id),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "encounter_id": str(row["encounter"]),
        "date": _date_str(row.get("date")),
        "reason": row.get("reason"),
        "class_display": row.get("class_code"),
    }


async def _query_soap_notes(
    pid: int,
    encounter_id: int,
    *,
    pool: aiomysql.Pool,
) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT f.id AS form_row_id, f.date, s.id, s.subjective, s.objective, "
            "s.assessment, s.plan "
            "FROM forms f INNER JOIN form_soap s ON s.id = f.form_id "
            "WHERE f.pid = %s AND f.encounter = %s AND f.formdir = 'soap' "
            "AND f.deleted = 0 AND (s.activity IS NULL OR s.activity = 1) "
            "ORDER BY f.date DESC",
            (pid, encounter_id),
        )
        rows = await cur.fetchall()
    return [
        {
            "id": f"soap-{row['id']}",
            "date": _date_str(row.get("date")),
            "subjective": row.get("subjective"),
            "objective": row.get("objective"),
            "assessment": row.get("assessment"),
            "plan": row.get("plan"),
        }
        for row in rows
    ]


async def _query_clinical_notes(
    pid: int,
    encounter_id: int,
    *,
    pool: aiomysql.Pool,
) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT id, date, clinical_notes_type, description "
            "FROM form_clinical_notes WHERE pid = %s AND encounter = %s "
            "AND (activity IS NULL OR activity = 1) ORDER BY date DESC",
            (pid, encounter_id),
        )
        rows = await cur.fetchall()
    return [
        {
            "id": f"clinical-note-{row['id']}",
            "date": _date_str(row.get("date")),
            "type_display": row.get("clinical_notes_type") or "Clinical note",
            "description": row.get("description"),
        }
        for row in rows
    ]


async def _query_vitals(
    pid: int,
    encounter_id: int,
    *,
    pool: aiomysql.Pool,
) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT v.id, f.date, v.bps, v.bpd, v.pulse, v.BMI, v.weight, "
            "v.oxygen_saturation "
            "FROM forms f INNER JOIN form_vitals v ON v.id = f.form_id "
            "WHERE f.pid = %s AND f.encounter = %s AND f.formdir = 'vitals' "
            "AND f.deleted = 0 AND v.activity = 1 "
            "ORDER BY f.date DESC",
            (pid, encounter_id),
        )
        rows = await cur.fetchall()
    return [_vitals_row(row) for row in rows]


async def _query_orders(
    pid: int,
    encounter_id: int,
    *,
    pool: aiomysql.Pool,
) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT po.procedure_order_id, po.uuid, po.date_ordered, po.order_status, "
            "po.procedure_order_type, poc.procedure_code, "
            "COALESCE(NULLIF(poc.procedure_order_title, ''), "
            "NULLIF(poc.procedure_name, '')) AS display "
            "FROM procedure_order AS po "
            "LEFT JOIN procedure_order_code AS poc "
            "ON poc.procedure_order_id = po.procedure_order_id "
            "WHERE po.patient_id = %s AND po.encounter_id = %s "
            "AND (po.activity IS NULL OR po.activity = 1) "
            "ORDER BY po.date_ordered DESC, po.procedure_order_id DESC",
            (pid, encounter_id),
        )
        rows = await cur.fetchall()
    return [
        {
            "id": _uuid_or_row_id(row.get("uuid"), int(row["procedure_order_id"])),
            "order_id": int(row["procedure_order_id"]),
            "display": str(row.get("display") or row.get("procedure_code") or "Order"),
            "code": str(row.get("procedure_code") or ""),
            "status": _clean(row.get("order_status")),
            "order_type": _clean(row.get("procedure_order_type")),
            "ordered_on": _date_str(row.get("date_ordered")),
        }
        for row in rows
    ]


def _vitals_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"vitals-{row['id']}",
        "date": _date_str(row.get("date")),
        "blood_pressure": "/".join(str(v) for v in [row.get("bps"), row.get("bpd")] if v),
        "pulse": _clean(row.get("pulse")),
        "bmi": _clean(row.get("BMI")),
        "weight": _clean(row.get("weight")),
        "oxygen_saturation": _clean(row.get("oxygen_saturation")),
    }


def _missing_sections(
    *,
    encounter: dict[str, Any] | None,
    soap_notes: list[dict[str, Any]],
    clinical_notes: list[dict[str, Any]],
    vitals: list[dict[str, Any]],
    orders: list[dict[str, Any]],
) -> list[str]:
    missing: list[str] = []
    if not encounter:
        missing.append("current_encounter")
    if not soap_notes and not clinical_notes:
        missing.append("encounter_notes")
    if not _has_soap_field(soap_notes, "assessment"):
        missing.append("assessment")
    if not _has_soap_field(soap_notes, "plan"):
        missing.append("plan")
    if not vitals:
        missing.append("vitals")
    if not orders:
        missing.append("orders")
    return missing


def _has_soap_field(notes: list[dict[str, Any]], field: str) -> bool:
    return any(str(note.get(field) or "").strip() for note in notes)


async def _emit_failure(
    *,
    audit_logger: AuditLogger,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
) -> None:
    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_encounter_draft_sources",
        patient_uuid=patient_uuid,
        failure_reason="not_authorized",
    )


def _uuid_or_row_id(value: object, fallback: int) -> str:
    if isinstance(value, bytes) and len(value) == 16:
        return str(UUID(bytes=value))
    return f"procedure-order-{fallback}"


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
