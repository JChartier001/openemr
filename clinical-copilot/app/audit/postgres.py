"""Postgres client for the audit_events table."""

from __future__ import annotations

import asyncpg

from .models import AuditEvent

_INSERT_SQL = """
INSERT INTO audit_events (
    request_id,
    event_type,
    physician_id,
    patient_uuid,
    query_text,
    tool_name,
    fhir_resource_type,
    fhir_resource_ids,
    resource_count,
    response_text,
    verification_status,
    latency_ms,
    token_input,
    token_output,
    cost_usd,
    failure_reason
) VALUES (
    $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16
)
"""


async def create_audit_pool(dsn: str, *, min_size: int = 1, max_size: int = 5) -> asyncpg.Pool:
    return await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size)


async def insert_audit_event(event: AuditEvent, *, conn: asyncpg.Connection) -> None:
    p = event.to_db_params()
    await conn.execute(
        _INSERT_SQL,
        p["request_id"],
        p["event_type"],
        p["physician_id"],
        p["patient_uuid"],
        p["query_text"],
        p["tool_name"],
        p["fhir_resource_type"],
        p["fhir_resource_ids"],
        p["resource_count"],
        p["response_text"],
        p["verification_status"],
        p["latency_ms"],
        p["token_input"],
        p["token_output"],
        p["cost_usd"],
        p["failure_reason"],
    )
