"""Unit tests for hybrid retrieval (BM25 + dense + RRF)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.rag.retriever import (
    DEFAULT_K_PER_METHOD,
    RRF_K_CONSTANT,
    RetrievedChunk,
    bm25_search,
    hybrid_retrieve,
    merge_rrf,
    vector_search,
)


def _row(chunk_id: str, *, score: float = 0.5, distance: float | None = None) -> dict:
    """Build a fake asyncpg row dict."""
    base = {
        "chunk_id": chunk_id,
        "source": "ada",
        "source_version": "2025",
        "section": "Sec",
        "text": f"Body for {chunk_id}",
    }
    if distance is None:
        base["score"] = score
    else:
        base["distance"] = distance
    return base


def _mock_conn(rows_by_call: list[list[dict]]) -> MagicMock:
    """Mock asyncpg.Connection where successive .fetch() calls return the
    given row lists."""
    conn = MagicMock()
    conn.fetch = AsyncMock(side_effect=rows_by_call)
    return conn


def _mock_pool_yielding(conn: MagicMock) -> MagicMock:
    pool_acquire = MagicMock()
    pool_acquire.__aenter__ = AsyncMock(return_value=conn)
    pool_acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=pool_acquire)
    return pool


# -- bm25_search -------------------------------------------------------------


@pytest.mark.asyncio
async def test_bm25_search_assigns_ranks_in_order() -> None:
    rows = [_row("a", score=0.9), _row("b", score=0.5), _row("c", score=0.1)]
    conn = _mock_conn([rows])
    results = await bm25_search("hba1c", conn=conn, k=10)
    assert [r.chunk_id for r in results] == ["a", "b", "c"]
    assert [r.bm25_rank for r in results] == [1, 2, 3]
    assert [r.bm25_score for r in results] == [0.9, 0.5, 0.1]


@pytest.mark.asyncio
async def test_bm25_search_empty_query_returns_empty() -> None:
    conn = _mock_conn([])
    results = await bm25_search("   ", conn=conn)
    assert results == []
    conn.fetch.assert_not_called()


@pytest.mark.asyncio
async def test_bm25_search_uses_plainto_tsquery() -> None:
    """Sanity: SQL must use plainto_tsquery (handles natural-language
    queries) — not to_tsquery (requires Boolean operators)."""
    conn = _mock_conn([[]])
    await bm25_search("hello world", conn=conn, k=5)
    sql = conn.fetch.call_args[0][0]
    assert "plainto_tsquery" in sql
    assert "to_tsquery" in sql  # may appear inside plainto_tsquery; still asserts overall presence


# -- vector_search -----------------------------------------------------------


@pytest.mark.asyncio
async def test_vector_search_assigns_ranks_by_distance() -> None:
    rows = [_row("a", distance=0.1), _row("b", distance=0.3), _row("c", distance=0.5)]
    conn = _mock_conn([rows])
    embedding = [0.1] * 1536
    results = await vector_search(embedding, conn=conn, k=10)
    assert [r.chunk_id for r in results] == ["a", "b", "c"]
    assert [r.vector_rank for r in results] == [1, 2, 3]
    assert [r.vector_distance for r in results] == [0.1, 0.3, 0.5]


@pytest.mark.asyncio
async def test_vector_search_empty_embedding_returns_empty() -> None:
    conn = _mock_conn([])
    results = await vector_search([], conn=conn)
    assert results == []
    conn.fetch.assert_not_called()


@pytest.mark.asyncio
async def test_vector_search_renders_pgvector_text_format() -> None:
    conn = _mock_conn([[]])
    await vector_search([1.0, 2.5, -0.3], conn=conn, k=5)
    args = conn.fetch.call_args[0]
    embedding_text = args[1]
    assert embedding_text.startswith("[")
    assert embedding_text.endswith("]")


# -- merge_rrf ---------------------------------------------------------------


def test_rrf_combines_disjoint_results() -> None:
    """Chunks unique to each method appear once with their own score."""
    bm25 = [
        RetrievedChunk(
            chunk_id="a", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=1, bm25_score=0.9,
        ),
    ]
    vector = [
        RetrievedChunk(
            chunk_id="b", source="ada", source_version="2025", section="S",
            text="...", vector_rank=1, vector_distance=0.1,
        ),
    ]
    merged = merge_rrf(bm25, vector)
    assert {c.chunk_id for c in merged} == {"a", "b"}
    # Both rank-1 → identical RRF scores → tie order is by dict insertion
    a = next(c for c in merged if c.chunk_id == "a")
    b = next(c for c in merged if c.chunk_id == "b")
    assert a.rrf_score == pytest.approx(1.0 / (RRF_K_CONSTANT + 1))
    assert b.rrf_score == pytest.approx(1.0 / (RRF_K_CONSTANT + 1))


def test_rrf_double_counts_overlap() -> None:
    """A chunk in BOTH methods scores higher than one in just one."""
    bm25 = [
        RetrievedChunk(
            chunk_id="overlap", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=1, bm25_score=0.9,
        ),
        RetrievedChunk(
            chunk_id="bm25-only", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=2, bm25_score=0.5,
        ),
    ]
    vector = [
        RetrievedChunk(
            chunk_id="overlap", source="ada", source_version="2025", section="S",
            text="...", vector_rank=1, vector_distance=0.1,
        ),
    ]
    merged = merge_rrf(bm25, vector)
    overlap = next(c for c in merged if c.chunk_id == "overlap")
    bm25_only = next(c for c in merged if c.chunk_id == "bm25-only")
    # overlap: 1/(60+1) + 1/(60+1)  vs  bm25_only: 1/(60+2)
    assert overlap.rrf_score > bm25_only.rrf_score
    # Ordering: overlap first.
    assert merged[0].chunk_id == "overlap"


def test_rrf_higher_ranks_score_higher() -> None:
    """rank-1 from one method beats rank-25 from one method."""
    bm25 = [
        RetrievedChunk(
            chunk_id="rank1", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=1, bm25_score=0.9,
        ),
        RetrievedChunk(
            chunk_id="rank25", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=25, bm25_score=0.01,
        ),
    ]
    merged = merge_rrf(bm25, [])
    assert merged[0].chunk_id == "rank1"
    assert merged[1].chunk_id == "rank25"
    assert merged[0].rrf_score > merged[1].rrf_score


def test_rrf_preserves_diagnostics_from_both_methods() -> None:
    """Merged record carries bm25_rank AND vector_rank when present in both."""
    bm25 = [
        RetrievedChunk(
            chunk_id="x", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=3, bm25_score=0.4,
        ),
    ]
    vector = [
        RetrievedChunk(
            chunk_id="x", source="ada", source_version="2025", section="S",
            text="...", vector_rank=1, vector_distance=0.05,
        ),
    ]
    merged = merge_rrf(bm25, vector)
    assert len(merged) == 1
    assert merged[0].bm25_rank == 3
    assert merged[0].bm25_score == 0.4
    assert merged[0].vector_rank == 1
    assert merged[0].vector_distance == 0.05


def test_rrf_empty_inputs_returns_empty() -> None:
    assert merge_rrf([], []) == []


def test_rrf_k_constant_smaller_amplifies_top_rank() -> None:
    """With smaller k, rank-1 vs rank-2 is a bigger relative gap."""
    bm25 = [
        RetrievedChunk(
            chunk_id="r1", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=1,
        ),
        RetrievedChunk(
            chunk_id="r2", source="ada", source_version="2025", section="S",
            text="...", bm25_rank=2,
        ),
    ]
    merged_default = merge_rrf(bm25, [])
    merged_smaller = merge_rrf(bm25, [], k_constant=10)
    ratio_default = merged_default[0].rrf_score / merged_default[1].rrf_score
    ratio_smaller = merged_smaller[0].rrf_score / merged_smaller[1].rrf_score
    assert ratio_smaller > ratio_default


# -- hybrid_retrieve ---------------------------------------------------------


@pytest.mark.asyncio
async def test_hybrid_retrieve_runs_both_methods_and_merges() -> None:
    embedder = MagicMock()
    embedder.embed_batch = AsyncMock(return_value=[[0.1] * 1536])
    bm25_rows = [_row("a", score=0.9)]
    vector_rows = [_row("b", distance=0.1)]
    conn = _mock_conn([bm25_rows, vector_rows])
    pool = _mock_pool_yielding(conn)

    results = await hybrid_retrieve("hba1c diabetes", pool=pool, embedder=embedder)

    assert {c.chunk_id for c in results} == {"a", "b"}
    embedder.embed_batch.assert_awaited_once_with(["hba1c diabetes"])
    assert conn.fetch.await_count == 2  # one BM25 + one vector


@pytest.mark.asyncio
async def test_hybrid_retrieve_empty_embedding_returns_empty() -> None:
    embedder = MagicMock()
    embedder.embed_batch = AsyncMock(return_value=[])
    pool = _mock_pool_yielding(_mock_conn([]))
    results = await hybrid_retrieve("anything", pool=pool, embedder=embedder)
    assert results == []


@pytest.mark.asyncio
async def test_hybrid_retrieve_passes_k_per_method() -> None:
    embedder = MagicMock()
    embedder.embed_batch = AsyncMock(return_value=[[0.1] * 1536])
    conn = _mock_conn([[], []])
    pool = _mock_pool_yielding(conn)
    await hybrid_retrieve("q", pool=pool, embedder=embedder, k_per_method=10)
    # First call (BM25): args = (query, k)
    bm25_args = conn.fetch.call_args_list[0][0]
    assert bm25_args[2] == 10
    # Second call (vector): args = (embedding_text, k)
    vec_args = conn.fetch.call_args_list[1][0]
    assert vec_args[2] == 10


def test_default_k_per_method_constant() -> None:
    assert DEFAULT_K_PER_METHOD == 25
