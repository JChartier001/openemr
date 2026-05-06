"""Postgres sidecar cache for Week 2 document extractions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import asyncpg


@dataclass(frozen=True, slots=True)
class ExtractionRecord:
    id: UUID
    document_reference_id: str
    doc_type: str
    strategy_version: str
    is_current: bool
    payload: dict[str, Any]


CREATE_EXTRACTIONS_SQL = """
CREATE TABLE IF NOT EXISTS extractions (
    id                       UUID PRIMARY KEY,
    document_reference_id    TEXT NOT NULL,
    doc_type                 TEXT NOT NULL,
    strategy_version         TEXT NOT NULL,
    is_current               BOOLEAN NOT NULL,
    payload                  JSONB NOT NULL,
    confidence_min           REAL,
    confidence_avg           REAL,
    field_count              INT,
    fields_dropped           INT,
    vlm_tokens_in            INT,
    vlm_tokens_out           INT,
    cost_usd                 NUMERIC(10, 5),
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    superseded_at            TIMESTAMPTZ
)
"""

CREATE_CURRENT_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS one_current_extraction_per_doc
    ON extractions(document_reference_id) WHERE is_current
"""


async def ensure_extractions_table(*, conn: asyncpg.Connection) -> None:
    await conn.execute(CREATE_EXTRACTIONS_SQL)
    await conn.execute(CREATE_CURRENT_INDEX_SQL)


async def find_current_extraction(
    *,
    conn: asyncpg.Connection,
    document_reference_id: str,
) -> ExtractionRecord | None:
    row = await conn.fetchrow(
        """
        SELECT id, document_reference_id, doc_type, strategy_version, is_current, payload
        FROM extractions
        WHERE document_reference_id = $1
          AND is_current = true
        """,
        document_reference_id,
    )
    return _record_from_row(row) if row else None


async def replace_current_extraction(
    *,
    conn: asyncpg.Connection,
    document_reference_id: str,
    doc_type: str,
    strategy_version: str,
    payload: dict[str, Any],
    confidence_min: float | None = None,
    confidence_avg: float | None = None,
    field_count: int | None = None,
    fields_dropped: int = 0,
    vlm_tokens_in: int | None = None,
    vlm_tokens_out: int | None = None,
    cost_usd: float | None = None,
) -> ExtractionRecord:
    async with conn.transaction():
        await conn.execute(
            """
            UPDATE extractions
            SET is_current = false,
                superseded_at = now()
            WHERE document_reference_id = $1
              AND is_current = true
            """,
            document_reference_id,
        )
        extraction_id = uuid4()
        await conn.execute(
            """
            INSERT INTO extractions (
                id,
                document_reference_id,
                doc_type,
                strategy_version,
                is_current,
                payload,
                confidence_min,
                confidence_avg,
                field_count,
                fields_dropped,
                vlm_tokens_in,
                vlm_tokens_out,
                cost_usd
            ) VALUES ($1, $2, $3, $4, true, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
            extraction_id,
            document_reference_id,
            doc_type,
            strategy_version,
            json.dumps(payload),
            confidence_min,
            confidence_avg,
            field_count,
            fields_dropped,
            vlm_tokens_in,
            vlm_tokens_out,
            cost_usd,
        )
    current = await find_current_extraction(conn=conn, document_reference_id=document_reference_id)
    if current is None:  # pragma: no cover - defensive only
        raise RuntimeError("failed to read current extraction after insert")
    return current


def _record_from_row(row: asyncpg.Record) -> ExtractionRecord:
    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    return ExtractionRecord(
        id=row["id"],
        document_reference_id=str(row["document_reference_id"]),
        doc_type=str(row["doc_type"]),
        strategy_version=str(row["strategy_version"]),
        is_current=bool(row["is_current"]),
        payload=dict(payload),
    )
