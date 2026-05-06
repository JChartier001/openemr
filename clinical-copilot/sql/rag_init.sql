-- Week 2 guideline retrieval schema.
-- pgvector is used for dense retrieval; Postgres full text search supplies
-- the sparse side. The MVP code also has a local lexical fallback for dev.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS guideline_chunks (
    chunk_id        TEXT PRIMARY KEY,
    source_name     TEXT NOT NULL,
    source_url      TEXT NOT NULL,
    guideline_year  INTEGER,
    section         TEXT NOT NULL,
    chunk_text      TEXT NOT NULL,
    embedding       vector(1536),
    search_vector   tsvector GENERATED ALWAYS AS
        (to_tsvector('english', coalesce(section, '') || ' ' || coalesce(chunk_text, '')))
        STORED,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Existing Week 2 draft volumes may have an older guideline_chunks shape:
-- source/source_version/text/text_tsv/indexed_at. Migrate those volumes in
-- place; the corpus is public guideline metadata, not patient data.
ALTER TABLE guideline_chunks
    ADD COLUMN IF NOT EXISTS source_name TEXT,
    ADD COLUMN IF NOT EXISTS source_url TEXT,
    ADD COLUMN IF NOT EXISTS guideline_year INTEGER,
    ADD COLUMN IF NOT EXISTS chunk_text TEXT,
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'guideline_chunks'
          AND column_name = 'source'
    ) THEN
        UPDATE guideline_chunks
        SET source_name = COALESCE(source_name, source)
        WHERE source_name IS NULL;

        ALTER TABLE guideline_chunks ALTER COLUMN source DROP NOT NULL;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'guideline_chunks'
          AND column_name = 'source_version'
    ) THEN
        ALTER TABLE guideline_chunks ALTER COLUMN source_version DROP NOT NULL;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'guideline_chunks'
          AND column_name = 'text'
    ) THEN
        UPDATE guideline_chunks
        SET chunk_text = COALESCE(chunk_text, text)
        WHERE chunk_text IS NULL;

        ALTER TABLE guideline_chunks ALTER COLUMN text DROP NOT NULL;
    END IF;
END $$;

UPDATE guideline_chunks
SET
    source_name = COALESCE(source_name, 'Unknown guideline'),
    source_url = COALESCE(source_url, ''),
    section = COALESCE(section, ''),
    chunk_text = COALESCE(chunk_text, '')
WHERE source_name IS NULL
   OR source_url IS NULL
   OR section IS NULL
   OR chunk_text IS NULL;

ALTER TABLE guideline_chunks
    ALTER COLUMN source_name SET NOT NULL,
    ALTER COLUMN source_url SET NOT NULL,
    ALTER COLUMN section SET NOT NULL,
    ALTER COLUMN chunk_text SET NOT NULL;

ALTER TABLE guideline_chunks
    ADD COLUMN IF NOT EXISTS search_vector tsvector GENERATED ALWAYS AS
        (to_tsvector('english', coalesce(section, '') || ' ' || coalesce(chunk_text, '')))
        STORED;

CREATE INDEX IF NOT EXISTS guideline_chunks_search_idx
    ON guideline_chunks USING GIN (search_vector);

CREATE INDEX IF NOT EXISTS guideline_chunks_embedding_hnsw_idx
    ON guideline_chunks USING hnsw (embedding vector_cosine_ops);
