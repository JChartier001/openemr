"""Runtime RAG modules (W2_ARCHITECTURE.md §6).

- ``retriever``: hybrid BM25 + dense + RRF over the indexed corpus.
- ``reranker`` (Phase E4): self-hosted cross-encoder rerank.

Index-time code (corpus parsing + embedding + upsert) lives in the
top-level ``rag/`` package; runtime code lives here under ``app.rag``.
"""

from __future__ import annotations

from app.rag.reranker import (
    DEFAULT_RERANKER_MODEL,
    DEFAULT_TOP_K,
    Reranker,
    RerankerModel,
)
from app.rag.retriever import (
    RetrievedChunk,
    bm25_search,
    hybrid_retrieve,
    merge_rrf,
    vector_search,
)

__all__ = [
    "DEFAULT_RERANKER_MODEL",
    "DEFAULT_TOP_K",
    "Reranker",
    "RerankerModel",
    "RetrievedChunk",
    "bm25_search",
    "hybrid_retrieve",
    "merge_rrf",
    "vector_search",
]
