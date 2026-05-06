-- Week 2 extraction sidecar schema.

CREATE TABLE IF NOT EXISTS extractions (
    id                       UUID PRIMARY KEY,
    document_reference_id    TEXT NOT NULL,
    doc_type                 TEXT NOT NULL,
    strategy_version         TEXT NOT NULL,
    is_current               BOOLEAN NOT NULL,
    payload                  JSONB NOT NULL,
    confidence_min           REAL,
    confidence_avg           REAL,
    field_count              INT,
    fields_dropped           INT,
    vlm_tokens_in            INT,
    vlm_tokens_out           INT,
    cost_usd                 NUMERIC(10, 5),
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    superseded_at            TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS one_current_extraction_per_doc
    ON extractions(document_reference_id) WHERE is_current;

CREATE INDEX IF NOT EXISTS extractions_document_reference_id_idx
    ON extractions(document_reference_id);

