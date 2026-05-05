"""Shared helpers for retrieval eval cases (Phase E5)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from app.rag.retriever import RetrievedChunk


def make_chunk(
    chunk_id: str,
    text: str,
    *,
    source: str = "ada",
    section: str = "Sec",
) -> RetrievedChunk:
    """Build a minimal RetrievedChunk for test assertions."""
    return RetrievedChunk(
        chunk_id=chunk_id,
        source=source,
        source_version="2025",
        section=section,
        text=text,
    )


def fake_row(
    chunk_id: str,
    *,
    source: str = "ada",
    section: str = "Sec",
    text: str | None = None,
    score: float | None = None,
    distance: float | None = None,
) -> dict:
    """Fake asyncpg row dict matching the SELECT lists in
    ``app/rag/retriever.py``."""
    base: dict = {
        "chunk_id": chunk_id,
        "source": source,
        "source_version": "2025",
        "section": section,
        "text": text or f"Body for {chunk_id}",
    }
    if score is not None:
        base["score"] = score
    if distance is not None:
        base["distance"] = distance
    return base


def mock_pool_returning(rows_by_call: list[list[dict]]) -> tuple[MagicMock, MagicMock]:
    """Build a mock pool whose connection's .fetch() returns successive row lists.

    Returns ``(pool, conn)`` so tests can also assert on conn.fetch.call_args.
    """
    conn = MagicMock()
    conn.fetch = AsyncMock(side_effect=rows_by_call)
    pool_acquire = MagicMock()
    pool_acquire.__aenter__ = AsyncMock(return_value=conn)
    pool_acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=pool_acquire)
    return pool, conn


def mock_embedder(vector: list[float] | None = None) -> MagicMock:
    """Mock embedder returning a single fake vector."""
    embedder = MagicMock()
    embedder.embed_batch = AsyncMock(return_value=[vector or [0.1] * 1536])
    return embedder


def mock_reranker_scoring(scores: list[float]) -> MagicMock:
    """Mock CrossEncoder-shaped model whose .predict() returns the given scores."""
    model = MagicMock()
    model.predict = MagicMock(return_value=scores)
    return model
