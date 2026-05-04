-- Clinical Co-Pilot RAG corpus table (W2_ARCHITECTURE.md §6).
-- Hybrid retrieval: BM25 (Postgres FTS) + dense (pgvector) + RRF merge +
-- self-hosted cross-encoder rerank.
--
-- The corpus is small (~150 chunks) and indexed once at deploy time by
-- clinical-copilot/rag/index.py. Re-indexed only on corpus or embedding
-- model changes.
--
-- Run order: independent of audit_init.sql; same database.
-- Idempotent: safe to re-apply.

-- pgvector extension. Provides the `vector` column type and HNSW indexes.
-- Requires pgvector to be installed in the Postgres image; on Railway,
-- we use the `pgvector/pgvector:pg16` image (or a derived image) which
-- ships the extension by default.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS guideline_chunks (
    chunk_id                 TEXT PRIMARY KEY,
    source                   TEXT NOT NULL CHECK (source IN ('usptsf', 'ada', 'jnc8', 'acc_aha')),
    source_version           TEXT NOT NULL,
    section                  TEXT,
    text                     TEXT NOT NULL,
    text_tsv                 TSVECTOR,
    embedding                vector(1536),
    indexed_at               TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- BM25 sparse-retrieval index (GIN on the tsvector column).
CREATE INDEX IF NOT EXISTS guideline_chunks_tsv_idx
    ON guideline_chunks USING GIN (text_tsv);

-- Dense ANN index (HNSW, cosine distance — matches text-embedding-3-small).
CREATE INDEX IF NOT EXISTS guideline_chunks_embedding_idx
    ON guideline_chunks USING hnsw (embedding vector_cosine_ops);

-- For corpus management / source filtering.
CREATE INDEX IF NOT EXISTS guideline_chunks_source_idx
    ON guideline_chunks (source, source_version);
