"""Clinical-guideline RAG corpus + indexer + retriever (W2_ARCHITECTURE.md §6).

Layout:
- ``rag/corpus/<source>/<chunk>.md`` — guideline chunks with YAML frontmatter.
- ``rag/index.py`` (Phase E2) — embeds + upserts chunks into Postgres.
- ``app.rag.retriever`` (Phase E3) — hybrid retrieval (BM25 + pgvector + RRF).
- ``app.rag.reranker`` (Phase E4) — self-hosted cross-encoder rerank.

The corpus is intentionally small (~15 chunks for MVP, ~150 target).
Per W2_ARCHITECTURE.md §6.4, growing the corpus is operational work
and not a code change.
"""
