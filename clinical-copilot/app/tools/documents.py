"""Read-only OpenEMR patient document metadata tool.

The tool intentionally returns metadata only. It does not read document
payloads, file paths, blobs, or ``document_data``.
"""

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

DOCUMENT_LIMIT = 12


class DocumentEntry(TypedDict):
    id: str
    document_id: int
    title: str
    category: str | None
    mime_type: str | None
    storage_type: str | None
    document_date: str | None
    created_on: str | None
    encounter_id: int | None


async def get_recent_documents(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[DocumentEntry]:
    _ = (fhir_client, token)
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await emit_tool_call(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            tool_name="get_recent_documents",
            patient_uuid=patient_uuid,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    pid = await _resolve_patient_pid(patient_uuid, pool=pool)
    documents = [] if pid is None else await _query_recent_documents(pid, pool=pool)

    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name="get_recent_documents",
        patient_uuid=patient_uuid,
        fhir_resource_type="DocumentReference",
        fhir_resource_ids=tuple(d["id"] for d in documents if d["id"]),
        resource_count=len(documents),
        latency_ms=timer.elapsed_ms(),
    )
    return documents


async def _query_recent_documents(
    pid: int,
    *,
    pool: aiomysql.Pool,
) -> list[DocumentEntry]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            """
            SELECT
                d.id,
                d.uuid,
                d.type,
                d.mimetype,
                d.date,
                d.docdate,
                d.name,
                d.encounter_id,
                GROUP_CONCAT(DISTINCT c.name ORDER BY c.name SEPARATOR ', ') AS category
            FROM documents AS d
            LEFT JOIN categories_to_documents AS ctd
                ON ctd.document_id = d.id
            LEFT JOIN categories AS c
                ON c.id = ctd.category_id
            WHERE d.foreign_id = %s
              AND (d.deleted IS NULL OR d.deleted = 0)
            GROUP BY
                d.id,
                d.uuid,
                d.type,
                d.mimetype,
                d.date,
                d.docdate,
                d.name,
                d.encounter_id
            ORDER BY COALESCE(d.docdate, DATE(d.date)) DESC, d.id DESC
            LIMIT %s
            """,
            (pid, DOCUMENT_LIMIT),
        )
        rows = await cur.fetchall()
    return [_row_to_document(row) for row in rows]


async def _resolve_patient_pid(patient_uuid: UUID, *, pool: aiomysql.Pool) -> int | None:
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute("SELECT pid FROM patient_data WHERE uuid = %s", (patient_uuid.bytes,))
        row = await cur.fetchone()
    return int(row[0]) if row is not None else None


def _row_to_document(row: dict[str, Any]) -> DocumentEntry:
    document_id = int(row["id"])
    title = str(row.get("name") or row.get("category") or "Document")
    return DocumentEntry(
        id=_uuid_or_row_id(row.get("uuid"), document_id),
        document_id=document_id,
        title=title,
        category=_clean(row.get("category")),
        mime_type=_clean(row.get("mimetype")),
        storage_type=_clean(row.get("type")),
        document_date=_date_str(row.get("docdate")),
        created_on=_date_str(row.get("date")),
        encounter_id=_int_or_none(row.get("encounter_id")),
    )


def _uuid_or_row_id(value: object, fallback: int) -> str:
    if isinstance(value, bytes) and len(value) == 16:
        return str(UUID(bytes=value))
    return f"document-{fallback}"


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


def _int_or_none(value: object) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None
