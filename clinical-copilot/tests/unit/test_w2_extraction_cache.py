"""Week 2 extraction cache behavior."""

from __future__ import annotations

from typing import Any

import pytest

from app.extraction.cache import find_current_extraction, replace_current_extraction


class _Tx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: object) -> None:
        return None


class _Conn:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def transaction(self) -> _Tx:
        return _Tx()

    async def execute(self, sql: str, *args: object) -> None:
        if sql.lstrip().startswith("UPDATE extractions"):
            document_reference_id = args[0]
            for row in self.rows:
                if row["document_reference_id"] == document_reference_id and row["is_current"]:
                    row["is_current"] = False
            return
        if sql.lstrip().startswith("INSERT INTO extractions"):
            (
                extraction_id,
                document_reference_id,
                doc_type,
                strategy_version,
                payload,
                *_,
            ) = args
            self.rows.append(
                {
                    "id": extraction_id,
                    "document_reference_id": document_reference_id,
                    "doc_type": doc_type,
                    "strategy_version": strategy_version,
                    "is_current": True,
                    "payload": payload,
                }
            )

    async def fetchrow(self, sql: str, *args: object) -> dict[str, Any] | None:
        _ = sql
        document_reference_id = args[0]
        for row in self.rows:
            if row["document_reference_id"] == document_reference_id and row["is_current"]:
                return row
        return None


@pytest.mark.asyncio
async def test_replace_current_extraction_supersedes_prior_row() -> None:
    conn = _Conn()
    first = await replace_current_extraction(
        conn=conn,  # type: ignore[arg-type]
        document_reference_id="doc-1",
        doc_type="lab_pdf",
        strategy_version="v1",
        payload={"version": 1},
    )
    second = await replace_current_extraction(
        conn=conn,  # type: ignore[arg-type]
        document_reference_id="doc-1",
        doc_type="lab_pdf",
        strategy_version="v2",
        payload={"version": 2},
    )
    current = await find_current_extraction(
        conn=conn,  # type: ignore[arg-type]
        document_reference_id="doc-1",
    )

    assert first.id != second.id
    assert current is not None
    assert current.strategy_version == "v2"
    assert current.payload == {"version": 2}
    assert sum(1 for row in conn.rows if row["is_current"]) == 1
