"""Unit tests for the extractions cache layer.

Mocks asyncpg so these tests run without a Postgres. Real-DB integration
verification lives in Phase D5's eval cases (which exercise the full
extract → persist → cache-hit path against a live Postgres).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from app.extraction.cache import (
    ExtractionRecord,
    _row_to_record,
    find_current,
    insert_extraction,
    replace_current,
    supersede_current,
)


def _record(**overrides: Any) -> ExtractionRecord:
    base: dict[str, Any] = {
        "document_reference_id": "docref-1",
        "doc_type": "lab_pdf",
        "strategy_version": "lab_pdf_schema-v1_prompt-v1_model-gpt-5.2",
        "is_current": True,
        "payload": {"results": [], "notes": None},
    }
    base.update(overrides)
    return ExtractionRecord(**base)


def _mock_conn(fetchrow_returns: Any = None, execute_returns: str = "") -> MagicMock:
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=fetchrow_returns)
    conn.execute = AsyncMock(return_value=execute_returns)
    return conn


def _mock_pool(conn: MagicMock) -> MagicMock:
    """Build a mock pool whose `async with pool.acquire() as conn` yields `conn`,
    and whose `async with conn.transaction()` is a no-op context manager."""
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=transaction)

    pool_acquire = MagicMock()
    pool_acquire.__aenter__ = AsyncMock(return_value=conn)
    pool_acquire.__aexit__ = AsyncMock(return_value=None)

    pool = MagicMock()
    pool.acquire = MagicMock(return_value=pool_acquire)
    return pool


# -- ExtractionRecord ---------------------------------------------------------


def test_record_defaults_id_and_created_at() -> None:
    r = _record()
    assert isinstance(r.id, UUID)
    assert isinstance(r.created_at, datetime)


def test_record_is_frozen() -> None:
    r = _record()
    # Frozen dataclasses raise FrozenInstanceError on attribute assignment.
    with pytest.raises(AttributeError):
        r.is_current = False  # type: ignore[misc]


# -- find_current ------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_current_returns_none_when_no_row() -> None:
    conn = _mock_conn(fetchrow_returns=None)
    result = await find_current("docref-missing", conn=conn)
    assert result is None
    conn.fetchrow.assert_awaited_once()
    sql, doc_ref = conn.fetchrow.call_args[0]
    assert "is_current = TRUE" in sql
    assert doc_ref == "docref-missing"


@pytest.mark.asyncio
async def test_find_current_parses_row_to_record() -> None:
    """Round-trip a fake asyncpg row through _row_to_record."""
    fake_row: dict[str, Any] = {
        "id": uuid4(),
        "document_reference_id": "docref-abc",
        "doc_type": "lab_pdf",
        "strategy_version": "lab_pdf_schema-v1_prompt-v1_model-gpt-5.2",
        "is_current": True,
        "payload": '{"results": [{"x": 1}], "notes": null}',  # JSONB → str from asyncpg
        "confidence_min": 0.85,
        "confidence_avg": 0.92,
        "field_count": 5,
        "fields_persisted": 5,
        "fields_dropped": 0,
        "vlm_tokens_in": 1500,
        "vlm_tokens_out": 800,
        "cost_usd": Decimal("0.0042"),
        "created_at": datetime(2026, 5, 4, 14, 0, 0, tzinfo=UTC),
        "superseded_at": None,
    }
    conn = _mock_conn(fetchrow_returns=fake_row)
    result = await find_current("docref-abc", conn=conn)
    assert result is not None
    assert result.document_reference_id == "docref-abc"
    assert result.payload == {"results": [{"x": 1}], "notes": None}
    assert result.confidence_avg == 0.92
    assert result.cost_usd == Decimal("0.0042")


def test_row_to_record_handles_dict_payload() -> None:
    """If asyncpg has a JSONB codec registered, payload comes back as a dict."""
    fake_row: dict[str, Any] = {
        "id": uuid4(),
        "document_reference_id": "d",
        "doc_type": "intake_form",
        "strategy_version": "x",
        "is_current": True,
        "payload": {"already": "a dict"},
        "confidence_min": None,
        "confidence_avg": None,
        "field_count": None,
        "fields_persisted": None,
        "fields_dropped": None,
        "vlm_tokens_in": None,
        "vlm_tokens_out": None,
        "cost_usd": None,
        "created_at": datetime(2026, 5, 4, tzinfo=UTC),
        "superseded_at": None,
    }
    rec = _row_to_record(fake_row)
    assert rec.payload == {"already": "a dict"}


# -- insert_extraction --------------------------------------------------------


@pytest.mark.asyncio
async def test_insert_extraction_serializes_payload_as_jsonb() -> None:
    conn = _mock_conn()
    rec = _record(payload={"key": "value", "nested": {"n": 1}})
    await insert_extraction(rec, conn=conn)
    conn.execute.assert_awaited_once()
    args = conn.execute.call_args[0]
    sql = args[0]
    assert "INSERT INTO extractions" in sql
    assert "::jsonb" in sql
    payload_arg = args[6]  # 6th positional after id, doc_ref, doc_type, strategy, is_current
    assert isinstance(payload_arg, str)
    import json as _json

    assert _json.loads(payload_arg) == {"key": "value", "nested": {"n": 1}}


@pytest.mark.asyncio
async def test_insert_extraction_includes_all_metadata() -> None:
    conn = _mock_conn()
    rec = _record(
        confidence_min=0.7,
        confidence_avg=0.85,
        field_count=10,
        fields_persisted=9,
        fields_dropped=1,
        vlm_tokens_in=2000,
        vlm_tokens_out=900,
        cost_usd=Decimal("0.0058"),
    )
    await insert_extraction(rec, conn=conn)
    args = conn.execute.call_args[0]
    # Order: id, doc_ref, doc_type, strategy, is_current, payload,
    #        confidence_min, confidence_avg, field_count, fields_persisted,
    #        fields_dropped, vlm_tokens_in, vlm_tokens_out, cost_usd
    assert args[7] == 0.7      # confidence_min
    assert args[8] == 0.85     # confidence_avg
    assert args[9] == 10       # field_count
    assert args[14] == Decimal("0.0058")  # cost_usd


# -- supersede_current --------------------------------------------------------


@pytest.mark.asyncio
async def test_supersede_current_returns_zero_when_no_match() -> None:
    conn = _mock_conn(execute_returns="UPDATE 0")
    n = await supersede_current("docref-missing", conn=conn)
    assert n == 0


@pytest.mark.asyncio
async def test_supersede_current_returns_count_when_matched() -> None:
    conn = _mock_conn(execute_returns="UPDATE 1")
    n = await supersede_current("docref-abc", conn=conn)
    assert n == 1
    sql, doc_ref = conn.execute.call_args[0]
    assert "is_current = FALSE" in sql
    assert "superseded_at = NOW()" in sql
    assert "WHERE document_reference_id = $1 AND is_current = TRUE" in sql
    assert doc_ref == "docref-abc"


# -- replace_current ----------------------------------------------------------


@pytest.mark.asyncio
async def test_replace_current_supersedes_then_inserts_in_transaction() -> None:
    conn = _mock_conn(execute_returns="UPDATE 1")
    pool = _mock_pool(conn)
    rec = _record(is_current=True)
    await replace_current(rec, pool=pool)

    # Two .execute() calls: SUPERSEDE then INSERT
    assert conn.execute.await_count == 2
    supersede_sql = conn.execute.call_args_list[0][0][0]
    insert_sql = conn.execute.call_args_list[1][0][0]
    assert "UPDATE extractions" in supersede_sql
    assert "INSERT INTO extractions" in insert_sql


@pytest.mark.asyncio
async def test_replace_current_rejects_non_current_record() -> None:
    pool = _mock_pool(_mock_conn())
    rec = _record(is_current=False)
    with pytest.raises(ValueError, match="is_current=True"):
        await replace_current(rec, pool=pool)


@pytest.mark.asyncio
async def test_replace_current_uses_a_transaction() -> None:
    """Both supersede and insert must run in the same transaction so a
    crash between them never leaves the partial-unique-index broken."""
    conn = _mock_conn(execute_returns="UPDATE 1")
    pool = _mock_pool(conn)
    rec = _record(is_current=True)
    await replace_current(rec, pool=pool)
    # conn.transaction() was called exactly once.
    conn.transaction.assert_called_once()
