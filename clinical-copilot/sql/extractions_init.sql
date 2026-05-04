-- Clinical Co-Pilot extractions table (W2_ARCHITECTURE.md §3.4).
-- Append-only sidecar storage for VLM extractions of uploaded documents.
-- The agent never writes to OpenEMR's clinical record; this table is the
-- source of truth for extracted facts and is what the cache lookup hits.
--
-- Re-extraction inserts a NEW row and flips is_current=false on the
-- previous current row (with superseded_at stamped). Old rows are retained
-- indefinitely for audit and historical-answer reproducibility.
--
-- Run order: after audit_init.sql (shares the same Postgres database).
-- Idempotent: safe to re-apply.

CREATE TABLE IF NOT EXISTS extractions (
    id                       UUID PRIMARY KEY,
    document_reference_id    TEXT NOT NULL,
    doc_type                 TEXT NOT NULL CHECK (doc_type IN ('lab_pdf', 'intake_form')),
    strategy_version         TEXT NOT NULL,
    is_current               BOOLEAN NOT NULL,
    payload                  JSONB NOT NULL,
    confidence_min           REAL,
    confidence_avg           REAL,
    field_count              INTEGER,
    fields_persisted         INTEGER,
    fields_dropped           INTEGER,
    vlm_tokens_in            INTEGER,
    vlm_tokens_out           INTEGER,
    cost_usd                 NUMERIC(10, 5),
    created_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    superseded_at            TIMESTAMPTZ
);

-- Cache lookup: at most one current extraction per document.
-- Partial unique index enforces is_current uniqueness without blocking history rows.
CREATE UNIQUE INDEX IF NOT EXISTS extractions_one_current_per_doc
    ON extractions (document_reference_id) WHERE is_current;

-- For listing all extractions of a doc (audit / history view).
CREATE INDEX IF NOT EXISTS extractions_doc_ref_id_idx
    ON extractions (document_reference_id);

-- For finding current extractions by strategy version (e.g. "all current
-- extractions still on the old prompt version" → bulk re-extract candidates).
CREATE INDEX IF NOT EXISTS extractions_strategy_idx
    ON extractions (strategy_version) WHERE is_current;

-- For audit replay by time.
CREATE INDEX IF NOT EXISTS extractions_created_at_idx
    ON extractions (created_at);
