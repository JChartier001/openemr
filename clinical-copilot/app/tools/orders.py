"""Read-only OpenEMR order tools for recent orders and pending results."""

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

ORDER_LIMIT = 12
PENDING_ORDER_STATUSES = frozenset({"", "pending", "routed", "incomplete"})
FINAL_REPORT_STATUSES = frozenset({"complete", "final", "corrected"})


class OrderEntry(TypedDict):
    id: str
    order_id: int
    code: str
    display: str
    order_type: str | None
    status: str | None
    ordered_on: str | None
    encounter_id: int | None
    provider_id: int | None
    result_status: str | None
    result_count: int


async def get_recent_orders(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[OrderEntry]:
    _ = (fhir_client, token)
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await _emit_order_failure(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            tool_name="get_recent_orders",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    pid = await _resolve_patient_pid(patient_uuid, pool=pool)
    if pid is None:
        orders: list[OrderEntry] = []
    else:
        orders = await _query_recent_orders(pid, pool=pool, pending_only=False)
    await _emit_order_success(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        patient_uuid=patient_uuid,
        tool_name="get_recent_orders",
        orders=orders,
        latency_ms=timer.elapsed_ms(),
    )
    return orders


async def get_pending_results(
    *,
    physician_id: int,
    patient_uuid: UUID,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
) -> list[OrderEntry]:
    _ = (fhir_client, token)
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await _emit_order_failure(
            audit_logger=audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            tool_name="get_pending_results",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    pid = await _resolve_patient_pid(patient_uuid, pool=pool)
    if pid is None:
        orders = []
    else:
        orders = await _query_recent_orders(pid, pool=pool, pending_only=True)
    await _emit_order_success(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        patient_uuid=patient_uuid,
        tool_name="get_pending_results",
        orders=orders,
        latency_ms=timer.elapsed_ms(),
    )
    return orders


async def _query_recent_orders(
    pid: int,
    *,
    pool: aiomysql.Pool,
    pending_only: bool,
) -> list[OrderEntry]:
    async with pool.acquire() as conn, conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute(
            """
            SELECT
                po.procedure_order_id,
                po.uuid,
                po.provider_id,
                po.encounter_id,
                po.date_ordered,
                po.order_status,
                po.procedure_order_type,
                poc.procedure_code,
                COALESCE(
                    NULLIF(poc.procedure_order_title, ''),
                    NULLIF(poc.procedure_name, '')
                ) AS display,
                COALESCE(MAX(rpt.report_status), '') AS result_status,
                COUNT(pr.procedure_result_id) AS result_count
            FROM procedure_order AS po
            LEFT JOIN procedure_order_code AS poc
                ON poc.procedure_order_id = po.procedure_order_id
            LEFT JOIN procedure_report AS rpt
                ON rpt.procedure_order_id = po.procedure_order_id
                AND (
                    rpt.procedure_order_seq = poc.procedure_order_seq
                    OR poc.procedure_order_seq IS NULL
                )
            LEFT JOIN procedure_result AS pr
                ON pr.procedure_report_id = rpt.procedure_report_id
            WHERE po.patient_id = %s
              AND (po.activity IS NULL OR po.activity = 1)
            GROUP BY
                po.procedure_order_id,
                po.uuid,
                po.provider_id,
                po.encounter_id,
                po.date_ordered,
                po.order_status,
                po.procedure_order_type,
                poc.procedure_code,
                poc.procedure_order_title,
                poc.procedure_name
            ORDER BY po.date_ordered DESC, po.procedure_order_id DESC
            LIMIT %s
            """,
            (pid, ORDER_LIMIT),
        )
        rows = await cur.fetchall()
    orders = [_row_to_order(row) for row in rows]
    if not pending_only:
        return orders
    return [order for order in orders if _is_pending(order)]


def _row_to_order(row: dict[str, Any]) -> OrderEntry:
    order_id = int(row["procedure_order_id"])
    display = str(row.get("display") or row.get("procedure_code") or "Order")
    return OrderEntry(
        id=_uuid_or_row_id(row.get("uuid"), order_id),
        order_id=order_id,
        code=str(row.get("procedure_code") or ""),
        display=display,
        order_type=_clean(row.get("procedure_order_type")),
        status=_clean(row.get("order_status")),
        ordered_on=_date_str(row.get("date_ordered")),
        encounter_id=_int_or_none(row.get("encounter_id")),
        provider_id=_int_or_none(row.get("provider_id")),
        result_status=_clean(row.get("result_status")),
        result_count=int(row.get("result_count") or 0),
    )


def _is_pending(order: OrderEntry) -> bool:
    status = (order.get("status") or "").lower()
    result_status = (order.get("result_status") or "").lower()
    return (
        status in PENDING_ORDER_STATUSES
        or order.get("result_count", 0) == 0
        or result_status not in FINAL_REPORT_STATUSES
    )


async def _resolve_patient_pid(patient_uuid: UUID, *, pool: aiomysql.Pool) -> int | None:
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute("SELECT pid FROM patient_data WHERE uuid = %s", (patient_uuid.bytes,))
        row = await cur.fetchone()
    return int(row[0]) if row is not None else None


async def _emit_order_failure(
    *,
    audit_logger: AuditLogger,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
    tool_name: str,
) -> None:
    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name=tool_name,
        patient_uuid=patient_uuid,
        failure_reason="not_authorized",
    )


async def _emit_order_success(
    *,
    audit_logger: AuditLogger,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
    tool_name: str,
    orders: list[OrderEntry],
    latency_ms: int,
) -> None:
    await emit_tool_call(
        audit_logger=audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        tool_name=tool_name,
        patient_uuid=patient_uuid,
        fhir_resource_type="ServiceRequest",
        fhir_resource_ids=tuple(order["id"] for order in orders if order["id"]),
        resource_count=len(orders),
        latency_ms=latency_ms,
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
