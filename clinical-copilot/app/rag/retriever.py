"""Hybrid retrieval — BM25 (Postgres FTS) + dense (pgvector) + RRF merge.

Per W2_ARCHITECTURE.md §6.3:

1. **Sparse (BM25)** via Postgres ``ts_rank_cd`` over the ``text_tsv``
   column populated by the indexer. Matches exact terms (drug names,
   abbreviations, numeric thresholds).
2. **Dense (cosine)** via pgvector's ``<=>`` operator over the
   ``embedding`` column. Matches conceptual similarity.
3. **Reciprocal Rank Fusion** combines the two ranked lists into a
   single deduplicated candidate set without needing the underlying
   scores to be on the same scale.

The reranker (Phase E4) is the quality gate; this module's job is to
produce a deduplicated, diverse candidate set of ~30 chunks for the
reranker to score.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace

import asyncpg

from rag.embedder import Embedder

logger = logging.getLogger(__name__)

DEFAULT_K_PER_METHOD = 25
"""How many candidates to pull from each retrieval method by default."""

RRF_K_CONSTANT = 60
"""The constant in the RRF formula 1/(k + rank). 60 is the value used
in the original RRF paper (Cormack et al., 2009) and is the de-facto
default in IR practice. Higher values flatten the rank importance;
lower values make top-rank documents dominate."""


@dataclass(frozen=True)
class RetrievedChunk:
    """One chunk surfaced by retrieval, with per-method diagnostic scores.

    Populated incrementally:
    - ``bm25_rank`` / ``bm25_score`` set by ``bm25_search``.
    - ``vector_rank`` / ``vector_distance`` set by ``vector_search``.
    - ``rrf_score`` set by ``merge_rrf``.
    - ``rerank_score`` set by ``Reranker.rerank`` (Phase E4).
    """

    chunk_id: str
    source: str
    source_version: str
    section: str | None
    text: str
    bm25_rank: int | None = None
    bm25_score: float | None = None
    vector_rank: int | None = None
    vector_distance: float | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None


# -- BM25 sparse retrieval ---------------------------------------------------

_BM25_SQL = """
SELECT
    chunk_id,
    source,
    source_version,
    section,
    text,
    ts_rank_cd(text_tsv, plainto_tsquery('english', $1)) AS score
FROM guideline_chunks
WHERE text_tsv @@ plainto_tsquery('english', $1)
ORDER BY score DESC
LIMIT $2
"""


async def bm25_search(
    query: str,
    *,
    conn: asyncpg.Connection,
    k: int = DEFAULT_K_PER_METHOD,
) -> list[RetrievedChunk]:
    """Top-k BM25 results for ``query``. Empty list when no matches.

    Uses ``plainto_tsquery`` so the caller can pass natural language;
    Postgres handles tokenization, punctuation, and stop-word removal.
    """
    if not query.strip():
        return []
    rows = await conn.fetch(_BM25_SQL, query, k)
    return [
        RetrievedChunk(
            chunk_id=row["chunk_id"],
            source=row["source"],
            source_version=row["source_version"],
            section=row["section"],
            text=row["text"],
            bm25_rank=rank,
            bm25_score=float(row["score"]),
        )
        for rank, row in enumerate(rows, start=1)
    ]


# -- Dense vector retrieval --------------------------------------------------

_VECTOR_SQL = """
SELECT
    chunk_id,
    source,
    source_version,
    section,
    text,
    (embedding <=> $1::vector) AS distance
FROM guideline_chunks
ORDER BY distance ASC
LIMIT $2
"""


async def vector_search(
    query_embedding: list[float],
    *,
    conn: asyncpg.Connection,
    k: int = DEFAULT_K_PER_METHOD,
) -> list[RetrievedChunk]:
    """Top-k dense (cosine) results for the given query embedding.

    The query embedding is rendered as pgvector's text format and cast
    via ``::vector`` so we don't need to register a per-pool codec.
    """
    if not query_embedding:
        return []
    embedding_text = "[" + ",".join(repr(float(x)) for x in query_embedding) + "]"
    rows = await conn.fetch(_VECTOR_SQL, embedding_text, k)
    return [
        RetrievedChunk(
            chunk_id=row["chunk_id"],
            source=row["source"],
            source_version=row["source_version"],
            section=row["section"],
            text=row["text"],
            vector_rank=rank,
            vector_distance=float(row["distance"]),
        )
        for rank, row in enumerate(rows, start=1)
    ]


# -- Reciprocal Rank Fusion --------------------------------------------------


def merge_rrf(
    bm25_results: list[RetrievedChunk],
    vector_results: list[RetrievedChunk],
    *,
    k_constant: int = RRF_K_CONSTANT,
) -> list[RetrievedChunk]:
    """Combine two ranked lists with Reciprocal Rank Fusion.

    RRF score for a chunk that appears in method M at rank ``r``::

        contribution_M = 1 / (k_constant + r)

    Total score is the sum of contributions across methods. Chunks are
    deduplicated by ``chunk_id``; the returned list preserves all
    diagnostic fields from both methods (bm25_rank, vector_rank, etc.)
    so callers can inspect why a chunk surfaced.
    """
    by_id: dict[str, RetrievedChunk] = {}
    rrf_scores: dict[str, float] = {}

    for chunk in bm25_results:
        by_id[chunk.chunk_id] = chunk
        rrf_scores[chunk.chunk_id] = (
            rrf_scores.get(chunk.chunk_id, 0.0)
            + 1.0 / (k_constant + (chunk.bm25_rank or 0))
        )

    for chunk in vector_results:
        if chunk.chunk_id in by_id:
            # Merge diagnostics from both methods onto one record.
            existing = by_id[chunk.chunk_id]
            by_id[chunk.chunk_id] = replace(
                existing,
                vector_rank=chunk.vector_rank,
                vector_distance=chunk.vector_distance,
            )
        else:
            by_id[chunk.chunk_id] = chunk
        rrf_scores[chunk.chunk_id] = (
            rrf_scores.get(chunk.chunk_id, 0.0)
            + 1.0 / (k_constant + (chunk.vector_rank or 0))
        )

    merged = [
        replace(by_id[cid], rrf_score=score)
        for cid, score in sorted(rrf_scores.items(), key=lambda kv: -kv[1])
    ]
    return merged


# -- High-level entry --------------------------------------------------------


async def hybrid_retrieve(
    query: str,
    *,
    pool: asyncpg.Pool,
    embedder: Embedder,
    k_per_method: int = DEFAULT_K_PER_METHOD,
) -> list[RetrievedChunk]:
    """End-to-end hybrid retrieval: embed the query, run BM25 + vector
    in one DB connection, merge with RRF.

    Returns the deduplicated, RRF-ranked candidate list. Caller (Phase E4
    reranker) re-scores the top of this list to pick the final 5.
    """
    embeddings = await embedder.embed_batch([query])
    if not embeddings:
        logger.warning("embedder returned no embedding for query %r", query)
        return []
    query_embedding = embeddings[0]

    async with pool.acquire() as conn:
        bm25_results = await bm25_search(query, conn=conn, k=k_per_method)
        vector_results = await vector_search(query_embedding, conn=conn, k=k_per_method)

    return merge_rrf(bm25_results, vector_results)
