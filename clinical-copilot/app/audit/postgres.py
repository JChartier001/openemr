"""Postgres client for audit and feedback tables."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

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


async def ensure_feedback_table(*, conn: asyncpg.Connection) -> None:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS copilot_feedback (
            id                  BIGSERIAL PRIMARY KEY,
            request_id          UUID NOT NULL,
            physician_id        INTEGER NOT NULL,
            patient_uuid        UUID NOT NULL,
            rating              TEXT NOT NULL CHECK (rating IN ('helpful','not_helpful')),
            comment             TEXT,
            session_id          TEXT,
            encounter_id        INTEGER,
            verification_status TEXT,
            failure_reasons     TEXT[],
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS copilot_feedback_request_id_idx "
        "ON copilot_feedback (request_id)"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS copilot_feedback_created_at_idx "
        "ON copilot_feedback (created_at)"
    )


async def insert_feedback(
    *,
    conn: asyncpg.Connection,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
    rating: str,
    comment: str | None,
    session_id: str | None,
    encounter_id: int | None,
    verification_status: str | None,
    failure_reasons: list[str],
    created_at: datetime,
) -> None:
    await conn.execute(
        """
        INSERT INTO copilot_feedback (
            request_id,
            physician_id,
            patient_uuid,
            rating,
            comment,
            session_id,
            encounter_id,
            verification_status,
            failure_reasons,
            created_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        """,
        request_id,
        physician_id,
        patient_uuid,
        rating,
        comment,
        session_id,
        encounter_id,
        verification_status,
        failure_reasons,
        created_at,
    )


async def feedback_request_belongs_to_principal(
    *,
    conn: asyncpg.Connection,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
) -> bool:
    return bool(
        await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1
                FROM audit_events
                WHERE request_id = $1
                  AND physician_id = $2
                  AND patient_uuid = $3
            )
            """,
            request_id,
            physician_id,
            patient_uuid,
        )
    )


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
