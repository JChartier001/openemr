"""Extractions cache + persistence (W2_ARCHITECTURE.md §3.4).

The agent never writes to OpenEMR's clinical record. Instead, the
intake-extractor persists every validated extraction here, in a sidecar
Postgres table that lives alongside the audit DB. The cache key is
``(document_reference_id, strategy_version)``: a future call with the
same document and the same strategy hits the cache; a strategy bump
(prompt/schema/model change) auto-invalidates.

The table is **append-only**. Re-extraction inserts a new row and flips
``is_current`` to false on the previous current row in the same
transaction (``replace_current``). Old rows are retained indefinitely
for audit and historical-answer reproducibility.

SQL: see ``clinical-copilot/sql/extractions_init.sql``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg

# Mirrors sql/extractions_init.sql column order exactly.
_FIND_CURRENT_SQL = """
SELECT id, document_reference_id, doc_type, strategy_version, is_current,
       payload, confidence_min, confidence_avg, field_count,
       fields_persisted, fields_dropped, vlm_tokens_in, vlm_tokens_out,
       cost_usd, created_at, superseded_at
FROM extractions
WHERE document_reference_id = $1 AND is_current = TRUE
"""

_INSERT_SQL = """
INSERT INTO extractions (
    id, document_reference_id, doc_type, strategy_version, is_current,
    payload, confidence_min, confidence_avg, field_count,
    fields_persisted, fields_dropped, vlm_tokens_in, vlm_tokens_out, cost_usd
) VALUES (
    $1, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, $10, $11, $12, $13, $14
)
"""

# `WHERE is_current = TRUE` keeps the partial-unique-index invariant safe
# (one current row per document at any time).
_SUPERSEDE_SQL = """
UPDATE extractions
SET is_current = FALSE, superseded_at = NOW()
WHERE document_reference_id = $1 AND is_current = TRUE
"""


@dataclass(frozen=True)
class ExtractionRecord:
    """In-process representation of one row in the ``extractions`` table.

    Fields mirror sql/extractions_init.sql. ``payload`` carries the
    validated Pydantic dump of the extracted facts (``LabReport`` or
    ``IntakeForm``) plus any per-page OCR words used for cross-check.
    """

    document_reference_id: str
    doc_type: str  # 'lab_pdf' | 'intake_form'
    strategy_version: str
    is_current: bool
    payload: dict[str, Any]
    id: UUID = field(default_factory=uuid4)
    confidence_min: float | None = None
    confidence_avg: float | None = None
    field_count: int | None = None
    fields_persisted: int | None = None
    fields_dropped: int | None = None
    vlm_tokens_in: int | None = None
    vlm_tokens_out: int | None = None
    cost_usd: Decimal | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    superseded_at: datetime | None = None


async def find_current(
    document_reference_id: str,
    *,
    conn: asyncpg.Connection,
) -> ExtractionRecord | None:
    """Return the current (``is_current=true``) extraction for a document, if any."""
    row = await conn.fetchrow(_FIND_CURRENT_SQL, document_reference_id)
    if row is None:
        return None
    return _row_to_record(row)


async def insert_extraction(
    record: ExtractionRecord,
    *,
    conn: asyncpg.Connection,
) -> None:
    """Insert one extraction row. Caller is responsible for ensuring the
    invariant (at most one is_current=TRUE per document) — use
    ``replace_current`` for the supersede-then-insert atomic flow."""
    await conn.execute(
        _INSERT_SQL,
        record.id,
        record.document_reference_id,
        record.doc_type,
        record.strategy_version,
        record.is_current,
        json.dumps(record.payload),  # asyncpg → ::jsonb cast in SQL
        record.confidence_min,
        record.confidence_avg,
        record.field_count,
        record.fields_persisted,
        record.fields_dropped,
        record.vlm_tokens_in,
        record.vlm_tokens_out,
        record.cost_usd,
    )


async def supersede_current(
    document_reference_id: str,
    *,
    conn: asyncpg.Connection,
) -> int:
    """Mark the current extraction (if any) as superseded. Returns row count."""
    result = await conn.execute(_SUPERSEDE_SQL, document_reference_id)
    # asyncpg returns "UPDATE N" — extract N.
    parts = result.split()
    return int(parts[-1]) if parts and parts[-1].isdigit() else 0


async def replace_current(
    record: ExtractionRecord,
    *,
    pool: asyncpg.Pool,
) -> None:
    """High-level write: in one transaction, supersede the current row
    (if any) and insert ``record`` as the new current row.

    Maintains the partial unique index invariant (at most one is_current
    row per document). The caller passes ``record`` with
    ``is_current=True``; this function does not flip the flag itself.
    """
    if not record.is_current:
        raise ValueError(
            "replace_current expects record.is_current=True; "
            "use insert_extraction for non-current rows"
        )
    async with pool.acquire() as conn, conn.transaction():
        await supersede_current(record.document_reference_id, conn=conn)
        await insert_extraction(record, conn=conn)


def _row_to_record(row: asyncpg.Record) -> ExtractionRecord:
    """Convert an asyncpg row to an ExtractionRecord.

    asyncpg returns JSONB columns as strings (no codec registered); we
    json.loads here so callers always get a dict.
    """
    payload_raw = row["payload"]
    if isinstance(payload_raw, str):
        payload: dict[str, Any] = json.loads(payload_raw)
    else:
        payload = dict(payload_raw)
    return ExtractionRecord(
        id=row["id"],
        document_reference_id=row["document_reference_id"],
        doc_type=row["doc_type"],
        strategy_version=row["strategy_version"],
        is_current=row["is_current"],
        payload=payload,
        confidence_min=row["confidence_min"],
        confidence_avg=row["confidence_avg"],
        field_count=row["field_count"],
        fields_persisted=row["fields_persisted"],
        fields_dropped=row["fields_dropped"],
        vlm_tokens_in=row["vlm_tokens_in"],
        vlm_tokens_out=row["vlm_tokens_out"],
        cost_usd=row["cost_usd"],
        created_at=row["created_at"],
        superseded_at=row["superseded_at"],
    )
