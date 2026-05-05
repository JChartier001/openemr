"""Unit tests for the corpus indexer.

Mocks asyncpg + Embedder so these tests run without Postgres or OpenAI.
Live integration is verified by running ``python -m rag.index`` against
a real Postgres in Phase H deploy verification.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from rag.embedder import EMBEDDING_DIM
from rag.index import _format_vector, index_chunks
from rag.loader import GuidelineChunk


def _chunk(chunk_id: str, source: str = "ada", text: str = "Body content.") -> GuidelineChunk:
    return GuidelineChunk(
        chunk_id=chunk_id,
        source=source,
        source_version="2025",
        section="Sec",
        text=text,
        tags=(),
    )


def _fake_embedder(
    *, dim: int = EMBEDDING_DIM, captured: list[list[str]] | None = None
) -> MagicMock:
    """Fake embedder that returns deterministic dim-length vectors.

    If ``captured`` is provided, every batch is appended so tests can
    verify what was sent.
    """

    async def embed_batch(texts: list[str]) -> list[list[float]]:
        if captured is not None:
            captured.append(list(texts))
        return [[float(i) / max(len(texts), 1)] * dim for i, _ in enumerate(texts)]

    embedder = MagicMock()
    embedder.embed_batch = AsyncMock(side_effect=embed_batch)
    return embedder


def _mock_pool() -> tuple[MagicMock, MagicMock]:
    """Return (pool, conn) where pool.acquire() yields conn."""
    conn = MagicMock()
    conn.execute = AsyncMock(return_value="INSERT 0 1")
    conn.fetch = AsyncMock(return_value=[])
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=transaction)
    pool_acquire = MagicMock()
    pool_acquire.__aenter__ = AsyncMock(return_value=conn)
    pool_acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=pool_acquire)
    return pool, conn


# -- _format_vector ----------------------------------------------------------


def test_format_vector_pgvector_text_format() -> None:
    s = _format_vector([1.0, 2.5, -0.3])
    # pgvector accepts '[v1,v2,...]' format
    assert s.startswith("[")
    assert s.endswith("]")
    assert "1.0" in s and "2.5" in s and "-0.3" in s


def test_format_vector_handles_ints() -> None:
    s = _format_vector([1, 2, 3])  # type: ignore[list-item]
    # Coerced to float
    assert "1.0" in s


# -- index_chunks ------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_chunks_empty_returns_zero_counts() -> None:
    embedder = _fake_embedder()
    pool, _ = _mock_pool()
    counts = await index_chunks([], embedder=embedder, pool=pool)
    assert counts == {"upserted": 0, "stale_deleted": 0, "embedded": 0}
    embedder.embed_batch.assert_not_called()


@pytest.mark.asyncio
async def test_index_chunks_embeds_in_order() -> None:
    captured: list[list[str]] = []
    embedder = _fake_embedder(captured=captured)
    pool, _ = _mock_pool()
    chunks = [_chunk("a", text="A"), _chunk("b", text="B"), _chunk("c", text="C")]
    counts = await index_chunks(chunks, embedder=embedder, pool=pool, batch_size=2)
    assert counts["embedded"] == 3
    assert counts["upserted"] == 3
    # Two batches: ["A", "B"] then ["C"]
    assert captured == [["A", "B"], ["C"]]


@pytest.mark.asyncio
async def test_index_chunks_upsert_args_match_chunk_fields() -> None:
    embedder = _fake_embedder()
    pool, conn = _mock_pool()
    chunk = _chunk(
        "ada-some-id",
        source="ada",
        text="A1C goal of <7%",
    )
    await index_chunks([chunk], embedder=embedder, pool=pool)

    # Inspect the upsert call.
    assert conn.execute.await_count == 1
    args = conn.execute.call_args[0]
    sql, *params = args
    assert "INSERT INTO guideline_chunks" in sql
    assert params[0] == "ada-some-id"
    assert params[1] == "ada"
    assert params[2] == "2025"
    assert params[3] == "Sec"
    assert params[4] == "A1C goal of <7%"
    assert params[5].startswith("[")  # pgvector text format


@pytest.mark.asyncio
async def test_index_chunks_rejects_wrong_dim_embedding() -> None:
    embedder = _fake_embedder(dim=512)  # too short
    pool, _ = _mock_pool()
    chunk = _chunk("a")
    with pytest.raises(RuntimeError, match="embedding dim mismatch"):
        await index_chunks([chunk], embedder=embedder, pool=pool)


@pytest.mark.asyncio
async def test_index_chunks_rejects_count_mismatch() -> None:
    """Embedder returns fewer vectors than inputs — must raise."""
    embedder = MagicMock()
    embedder.embed_batch = AsyncMock(
        return_value=[[0.0] * EMBEDDING_DIM]  # only 1 vector
    )
    pool, _ = _mock_pool()
    chunks = [_chunk("a"), _chunk("b")]
    with pytest.raises(RuntimeError, match="returned 1 vectors for 2"):
        await index_chunks(chunks, embedder=embedder, pool=pool)


@pytest.mark.asyncio
async def test_index_chunks_purge_stale_deletes_orphans() -> None:
    embedder = _fake_embedder()
    pool, conn = _mock_pool()

    # Simulate the DB already having two extra chunk_ids that aren't on disk.
    async def fetch_returns(_query: str) -> list[dict[str, str]]:
        return [
            {"chunk_id": "a"},
            {"chunk_id": "stale-1"},
            {"chunk_id": "stale-2"},
        ]

    conn.fetch = AsyncMock(side_effect=fetch_returns)
    chunks = [_chunk("a")]
    counts = await index_chunks(chunks, embedder=embedder, pool=pool, purge_stale=True)

    assert counts["upserted"] == 1
    assert counts["stale_deleted"] == 2
    # Verify the DELETE was called with the stale ids.
    delete_calls = [
        call for call in conn.execute.call_args_list if "DELETE" in call[0][0]
    ]
    assert len(delete_calls) == 1
    assert delete_calls[0][0][1] == ["stale-1", "stale-2"]


@pytest.mark.asyncio
async def test_index_chunks_purge_stale_skipped_when_off() -> None:
    embedder = _fake_embedder()
    pool, conn = _mock_pool()

    async def fetch_returns(_query: str) -> list[dict[str, str]]:
        return [{"chunk_id": "a"}, {"chunk_id": "stale"}]

    conn.fetch = AsyncMock(side_effect=fetch_returns)
    chunks = [_chunk("a")]
    counts = await index_chunks(chunks, embedder=embedder, pool=pool, purge_stale=False)

    assert counts["stale_deleted"] == 0
    # No DELETE issued.
    delete_calls = [
        call for call in conn.execute.call_args_list if "DELETE" in call[0][0]
    ]
    assert delete_calls == []


@pytest.mark.asyncio
async def test_index_chunks_uses_transaction() -> None:
    """Atomicity: all upserts run in one transaction so a mid-run crash
    leaves the index in a consistent state."""
    embedder = _fake_embedder()
    pool, conn = _mock_pool()
    await index_chunks([_chunk("a")], embedder=embedder, pool=pool)
    conn.transaction.assert_called_once()


@pytest.mark.asyncio
async def test_index_chunks_with_real_corpus_passes_through(tmp_path: Path) -> None:
    """Smoke-test the indexer end-to-end with the loader against a synthetic
    corpus. Verifies the GuidelineChunk → upsert wiring without DB or OpenAI."""
    from rag.loader import discover_chunks

    (tmp_path / "ada").mkdir()
    (tmp_path / "ada" / "x.md").write_text(
        '---\nchunk_id: x-1\nsource: ada\nsource_version: "2025"\nsection: "S"\n'
        "---\nBody.\n"
    )
    chunks = discover_chunks(tmp_path)
    embedder = _fake_embedder()
    pool, conn = _mock_pool()
    counts = await index_chunks(chunks, embedder=embedder, pool=pool)
    assert counts["upserted"] == 1
    assert conn.execute.await_count == 1
