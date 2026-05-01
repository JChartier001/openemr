"""Deterministic patient summary for the auto-open drawer."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from time import monotonic
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import aiomysql

from app.audit.logger import AuditLogger
from app.audit.models import AuditEvent, EventType, VerificationStatus
from app.auth.authorize import (
    is_authorized_by_uuid,
    reset_embedded_chart_patient,
    set_embedded_chart_patient,
)
from app.auth.bootstrap import OPENEMR_SESSION_TOKEN
from app.auth.errors import NotAuthorizedError
from app.tools.allergies import get_allergies
from app.tools.clinical_notes import get_clinical_notes
from app.tools.conditions import get_conditions
from app.tools.encounters import get_encounters
from app.tools.fhir_client import FHIRClient
from app.tools.lab_results import get_lab_results
from app.tools.medications import get_medications
from app.tools.patient_summary import get_patient_summary
from app.tools.vitals import get_vitals

SUMMARY_TOOL_TIMEOUT_SECONDS = 2.5
SUMMARY_ITEM_LIMIT = 10


async def build_patient_summary(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    openemr_tz: str,
    chart_patient_uuid: UUID | None = None,
    encounter_id: int | None = None,
    request_id: UUID | None = None,
) -> dict[str, Any]:
    """Fetch and format a source-backed summary without LLM generation."""
    context_token = set_embedded_chart_patient(chart_patient_uuid)
    try:
        if token == OPENEMR_SESSION_TOKEN:
            return await _build_patient_summary_from_openemr_session(
                physician_id=physician_id,
                patient_uuid=patient_uuid,
                pool=pool,
                audit_logger=audit_logger,
                openemr_tz=openemr_tz,
                encounter_id=encounter_id,
                request_id=request_id,
            )
        return await _build_patient_summary(
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            pool=pool,
            fhir_client=fhir_client,
            token=token,
            audit_logger=audit_logger,
            openemr_tz=openemr_tz,
            request_id=request_id,
        )
    finally:
        reset_embedded_chart_patient(context_token)


async def _build_patient_summary(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    openemr_tz: str,
    request_id: UUID | None = None,
) -> dict[str, Any]:
    rid = request_id or uuid4()
    start = monotonic()
    await audit_logger.log(
        AuditEvent(
            request_id=rid,
            event_type=EventType.REQUEST_STARTED,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            query_text="auto_summary",
        )
    )

    allowed = await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    )
    if not allowed:
        latency_ms = int((monotonic() - start) * 1000)
        await audit_logger.log(
            AuditEvent(
                request_id=rid,
                event_type=EventType.REQUEST_FAILED,
                physician_id=physician_id,
                patient_uuid=patient_uuid,
                failure_reason="not_authorized",
                latency_ms=latency_ms,
            )
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    common: dict[str, Any] = {
        "physician_id": physician_id,
        "patient_uuid": patient_uuid,
        "pool": pool,
        "fhir_client": fhir_client,
        "token": token,
        "audit_logger": audit_logger,
        "request_id": rid,
        "openemr_tz": openemr_tz,
    }
    calls = {
        "patient": get_patient_summary(**common),
        "medications": get_medications(**common),
        "allergies": get_allergies(**common),
        "labs": get_lab_results(**common),
        "vitals": get_vitals(**common),
        "conditions": get_conditions(**common),
        "encounters": get_encounters(**common),
        "clinical_notes": get_clinical_notes(**common),
    }
    results = await asyncio.gather(
        *(_bounded(name, coro) for name, coro in calls.items()),
        return_exceptions=False,
    )
    data = {name: value for name, value, _latency_ms in results}
    gaps = [
        {"section": name, "reason": str(value)}
        for name, value, _latency_ms in results
        if isinstance(value, Exception)
    ]
    tool_latencies = {name: latency_ms for name, _value, latency_ms in results}

    total_latency_ms = int((monotonic() - start) * 1000)
    summary_body = {
        "patient": _none_if_error(data["patient"]),
        "active_medications": _limit(_list_or_empty(data["medications"])),
        "allergies": _limit(_list_or_empty(data["allergies"])),
        "recent_labs": _limit(_list_or_empty(data["labs"])),
        "recent_vitals": _limit(_list_or_empty(data["vitals"])),
        "conditions": _limit(_list_or_empty(data["conditions"])),
        "current_encounter": None,
        "recent_encounters": _limit(_list_or_empty(data["encounters"])),
        "clinical_notes": _limit(_list_or_empty(data["clinical_notes"])),
    }
    summary_body["narrative"] = _summary_narrative(summary_body, openemr_tz=openemr_tz)
    payload = {
        "request_id": str(rid),
        "verification_status": VerificationStatus.VERIFIED.value,
        "source_status": "partial" if gaps else "complete",
        "patient_uuid": str(patient_uuid),
        "summary": summary_body,
        "gaps": gaps,
        "citations": _summary_citations(data),
        "latency_ms": total_latency_ms,
        "tool_latencies_ms": tool_latencies,
    }

    await audit_logger.log(
        AuditEvent(
            request_id=rid,
            event_type=EventType.REQUEST_COMPLETED,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            verification_status=VerificationStatus.VERIFIED,
            latency_ms=total_latency_ms,
            failure_reason=" | ".join(f"{g['section']}:{g['reason']}" for g in gaps) or None,
        )
    )
    return payload


async def _build_patient_summary_from_openemr_session(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    audit_logger: AuditLogger,
    openemr_tz: str,
    encounter_id: int | None = None,
    request_id: UUID | None = None,
) -> dict[str, Any]:
    """Build the drawer summary from read-only OpenEMR tables.

    This path is used when OpenEMR's PHP session and ACL already authorized the
    embedded patient chart. It avoids a second OAuth/SMART ceremony for the
    auto-open summary.
    """
    rid = request_id or uuid4()
    start = monotonic()
    await audit_logger.log(
        AuditEvent(
            request_id=rid,
            event_type=EventType.REQUEST_STARTED,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            query_text="auto_summary_openemr_session",
        )
    )

    pid = await _resolve_patient_pid_for_summary(patient_uuid, pool=pool)
    if pid is None:
        raise NotAuthorizedError(f"patient {patient_uuid} not found")

    current_encounter = None
    if encounter_id is not None:
        current_encounter = await _db_encounter(pid, encounter_id, pool=pool)
        if current_encounter is None:
            raise NotAuthorizedError(
                f"encounter {encounter_id} not found for patient {patient_uuid}"
            )

    calls = {
        "patient": _db_patient(patient_uuid, pool=pool),
        "medications": _db_medications(pid, pool=pool),
        "allergies": _db_list_items(pid, "allergy", pool=pool),
        "conditions": _db_list_items(pid, "medical_problem", pool=pool),
        "encounters": _db_encounters(pid, pool=pool),
        "vitals": _db_vitals(pid, pool=pool),
    }
    results = await asyncio.gather(
        *(_bounded(name, coro) for name, coro in calls.items()),
        return_exceptions=False,
    )
    data = {name: value for name, value, _latency_ms in results}
    gaps = [
        {"section": name, "reason": str(value)}
        for name, value, _latency_ms in results
        if isinstance(value, Exception)
    ]
    total_latency_ms = int((monotonic() - start) * 1000)
    summary_body = {
        "patient": _none_if_error(data["patient"]),
        "active_medications": _limit(_list_or_empty(data["medications"])),
        "allergies": _limit(_list_or_empty(data["allergies"])),
        "recent_labs": [],
        "recent_vitals": _limit(_list_or_empty(data["vitals"])),
        "conditions": _limit(_list_or_empty(data["conditions"])),
        "current_encounter": current_encounter,
        "recent_encounters": _limit(_list_or_empty(data["encounters"])),
        "clinical_notes": [],
    }
    summary_body["narrative"] = _summary_narrative(summary_body, openemr_tz=openemr_tz)
    payload = {
        "request_id": str(rid),
        "verification_status": VerificationStatus.VERIFIED.value,
        "source_status": "partial" if gaps else "complete",
        "patient_uuid": str(patient_uuid),
        "summary": summary_body,
        "gaps": gaps,
        "citations": _summary_citations(data),
        "latency_ms": total_latency_ms,
        "tool_latencies_ms": {name: latency_ms for name, _value, latency_ms in results},
    }
    await audit_logger.log(
        AuditEvent(
            request_id=rid,
            event_type=EventType.REQUEST_COMPLETED,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            verification_status=VerificationStatus.VERIFIED,
            latency_ms=total_latency_ms,
            failure_reason=" | ".join(f"{g['section']}:{g['reason']}" for g in gaps) or None,
        )
    )
    return payload


async def _bounded(name: str, coro: Any) -> tuple[str, Any, int]:
    start = monotonic()
    try:
        return (
            name,
            await asyncio.wait_for(coro, timeout=SUMMARY_TOOL_TIMEOUT_SECONDS),
            int((monotonic() - start) * 1000),
        )
    except Exception as exc:
        return name, exc, int((monotonic() - start) * 1000)


def _none_if_error(value: Any) -> Any | None:
    return None if isinstance(value, Exception) else value


def _list_or_empty(value: Any) -> list[Any]:
    if isinstance(value, Exception) or not isinstance(value, list):
        return []
    return list(value)


def _limit(items: list[Any]) -> list[Any]:
    return [dict(item) if isinstance(item, dict) else item for item in items[:SUMMARY_ITEM_LIMIT]]


def _summary_narrative(summary: dict[str, Any], *, openemr_tz: str) -> str:
    patient = summary.get("patient") if isinstance(summary.get("patient"), dict) else {}
    name = str(patient.get("name") or "This patient")
    age = _age_years(patient.get("birth_date"), openemr_tz=openemr_tz)
    gender = _gender_label(patient.get("gender"))
    demographics = f"{age}-year-old {gender}" if age is not None else gender

    conditions = _names(
        summary.get("conditions"),
        "display",
        fallback_keys=("diagnosis", "title"),
    )
    meds = _names(summary.get("active_medications"), "medication")
    allergies = _names(summary.get("allergies"), "substance")
    current_encounter = summary.get("current_encounter")
    if not isinstance(current_encounter, dict):
        current_encounter = None
    encounters = summary.get("recent_encounters")
    latest_encounter = (
        current_encounter
        or (encounters[0] if isinstance(encounters, list) and encounters else {})
    )
    chief_complaint = ""
    if isinstance(latest_encounter, dict):
        chief_complaint = str(
            latest_encounter.get("reason") or latest_encounter.get("class_display") or ""
        ).strip()

    condition_text = _sentence_list(conditions, empty="no active conditions returned")
    if demographics == "patient":
        first = f"{name} has a history of {condition_text}."
    else:
        first = f"{name} is a {demographics} with a history of {condition_text}."
    if chief_complaint:
        encounter_date = (
            latest_encounter.get("period_start")
            if isinstance(latest_encounter, dict)
            else None
        )
        date_text = f" on {_date_only(encounter_date)}" if encounter_date else ""
        first += (
            " The most recent documented chief complaint/reason was "
            f"{chief_complaint}{date_text}."
        )

    med_text = _sentence_list(meds, empty="no active medications returned")
    allergy_text = _sentence_list(allergies, empty="no allergies returned")
    return f"{first} Current medications include {med_text}. Allergies include {allergy_text}."


def _age_years(value: Any, *, openemr_tz: str) -> int | None:
    if not value:
        return None
    try:
        born = date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    today = datetime.now(ZoneInfo(openemr_tz)).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _gender_label(value: Any) -> str:
    gender = str(value or "").strip().lower()
    if gender in {"male", "m"}:
        return "male patient"
    if gender in {"female", "f"}:
        return "female patient"
    return "patient"


def _names(
    values: Any,
    key: str,
    *,
    fallback_keys: tuple[str, ...] = (),
) -> list[str]:
    if not isinstance(values, list):
        return []
    names: list[str] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        value = item.get(key)
        for fallback in fallback_keys:
            if value:
                break
            value = item.get(fallback)
        text = str(value or "").strip()
        if text:
            names.append(text)
    return names


def _sentence_list(values: list[str], *, empty: str) -> str:
    if not values:
        return empty
    values = values[:4]
    if len(values) == 1:
        return values[0]
    return ", ".join(values[:-1]) + f", and {values[-1]}"


def _date_only(value: Any) -> str:
    return str(value)[:10]


def _summary_citations(data: dict[str, Any]) -> list[dict[str, str]]:
    citations: list[dict[str, str]] = []
    patient_items = [data.get("patient")] if not isinstance(data.get("patient"), Exception) else []
    resource_map = {
        "patient": ("Patient", patient_items),
        "medications": ("MedicationRequest", _list_or_empty(data.get("medications"))),
        "allergies": ("AllergyIntolerance", _list_or_empty(data.get("allergies"))),
        "labs": ("Observation", _list_or_empty(data.get("labs"))),
        "vitals": ("Observation", _list_or_empty(data.get("vitals"))),
        "conditions": ("Condition", _list_or_empty(data.get("conditions"))),
        "encounters": ("Encounter", _list_or_empty(data.get("encounters"))),
        "clinical_notes": ("DocumentReference", _list_or_empty(data.get("clinical_notes"))),
    }
    for section, (resource_type, items) in resource_map.items():
        for item in items[:SUMMARY_ITEM_LIMIT]:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            citations.append(
                {
                    "section": section,
                    "resource_type": resource_type,
                    "resource_id": str(item["id"]),
                }
            )
    return citations


async def _resolve_patient_pid_for_summary(
    patient_uuid: UUID,
    *,
    pool: aiomysql.Pool,
) -> int | None:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT pid FROM patient_data WHERE uuid = %s",
            (patient_uuid.bytes,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return int(row["pid"])


async def _db_patient(patient_uuid: UUID, *, pool: aiomysql.Pool) -> dict[str, Any] | None:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT pid, fname, lname, DOB, sex FROM patient_data WHERE uuid = %s",
            (patient_uuid.bytes,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return {
        "id": str(patient_uuid),
        "name": " ".join(part for part in [row.get("fname"), row.get("lname")] if part),
        "birth_date": _date_str(row.get("DOB")),
        "gender": row.get("sex"),
    }


async def _db_medications(pid: int, *, pool: aiomysql.Pool) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT id, drug, start_date, dosage, drug_dosage_instructions "
            "FROM prescriptions WHERE patient_id = %s AND active = 1 "
            "ORDER BY COALESCE(start_date, date_added) DESC LIMIT %s",
            (pid, SUMMARY_ITEM_LIMIT),
        )
        rows = await cur.fetchall()
    return [
        {
            "id": str(row["id"]),
            "medication": row.get("drug") or "",
            "status": "active",
            "authored_on": _date_str(row.get("start_date")),
            "dosage": row.get("drug_dosage_instructions") or row.get("dosage"),
        }
        for row in rows
    ]


async def _db_list_items(
    pid: int,
    list_type: str,
    *,
    pool: aiomysql.Pool,
) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT id, title, begdate, enddate, diagnosis, reaction, severity_al, activity "
            "FROM lists WHERE pid = %s AND type = %s "
            "AND (activity IS NULL OR activity = 1) "
            "ORDER BY COALESCE(begdate, date) DESC LIMIT %s",
            (pid, list_type, SUMMARY_ITEM_LIMIT),
        )
        rows = await cur.fetchall()
    if list_type == "allergy":
        return [
            {
                "id": str(row["id"]),
                "substance": row.get("title") or "",
                "criticality": row.get("severity_al"),
                "reaction": row.get("reaction"),
                "clinical_status": "active" if row.get("activity") else None,
            }
            for row in rows
        ]
    return [
        {
            "id": str(row["id"]),
            "display": row.get("title") or row.get("diagnosis") or "",
            "clinical_status": "active" if row.get("activity") else None,
            "onset_date": _date_str(row.get("begdate")),
        }
        for row in rows
    ]


async def _db_encounters(pid: int, *, pool: aiomysql.Pool) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT id, encounter, date, reason, class_code FROM form_encounter "
            "WHERE pid = %s ORDER BY date DESC LIMIT %s",
            (pid, SUMMARY_ITEM_LIMIT),
        )
        rows = await cur.fetchall()
    return [
        {
            "id": str(row["id"]),
            "encounter_id": str(row["encounter"]),
            "period_start": _date_str(row.get("date")),
            "reason": row.get("reason"),
            "class_display": row.get("class_code"),
            "status": "finished",
        }
        for row in rows
    ]


async def _db_encounter(
    pid: int,
    encounter_id: int,
    *,
    pool: aiomysql.Pool,
) -> dict[str, Any] | None:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT id, encounter, date, reason, class_code FROM form_encounter "
            "WHERE pid = %s AND encounter = %s LIMIT 1",
            (pid, encounter_id),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "encounter_id": str(row["encounter"]),
        "period_start": _date_str(row.get("date")),
        "reason": row.get("reason"),
        "class_display": row.get("class_code"),
        "status": "in-progress",
    }


async def _db_vitals(pid: int, *, pool: aiomysql.Pool) -> list[dict[str, Any]]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            "SELECT id, date, bps, bpd, pulse, BMI, weight, oxygen_saturation "
            "FROM form_vitals WHERE pid = %s AND activity = 1 "
            "ORDER BY date DESC LIMIT 1",
            (pid,),
        )
        row = await cur.fetchone()
    if row is None:
        return []
    vitals: list[dict[str, Any]] = []
    if row.get("bps") or row.get("bpd"):
        vitals.append(
            {
                "id": f"{row['id']}-bp",
                "display": "Blood pressure",
                "value": "/".join(str(v) for v in [row.get("bps"), row.get("bpd")] if v),
                "unit": "mmHg",
                "effective_date": _date_str(row.get("date")),
            }
        )
    for key, label, unit in [
        ("pulse", "Pulse", "bpm"),
        ("BMI", "BMI", "kg/m2"),
        ("weight", "Weight", "lb"),
        ("oxygen_saturation", "Oxygen saturation", "%"),
    ]:
        if row.get(key) is not None:
            vitals.append(
                {
                    "id": f"{row['id']}-{key}",
                    "display": label,
                    "value": str(row[key]),
                    "unit": unit,
                    "effective_date": _date_str(row.get("date")),
                }
            )
    return vitals


def _date_str(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)
