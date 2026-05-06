-- Clinical Co-Pilot audit schema.
-- Run by Postgres at first init from /docker-entrypoint-initdb.d/.
-- Idempotent: safe to re-apply (CREATE TABLE / INDEX IF NOT EXISTS).

CREATE TABLE IF NOT EXISTS audit_events (
    id                  BIGSERIAL PRIMARY KEY,
    request_id          UUID NOT NULL,
    event_type          TEXT NOT NULL CHECK (event_type IN
                            ('request_started','tool_call','request_completed','request_failed',
                             'extraction_created','extraction_replaced','extraction_failed',
                             'unsupported_format','rag_retrieved','supervisor_route')),
    physician_id        INTEGER NOT NULL,
    patient_uuid        UUID,
    query_text          TEXT,
    tool_name           TEXT,
    fhir_resource_type  TEXT,
    fhir_resource_ids   TEXT[],
    resource_count      INTEGER,
    response_text       TEXT,
    verification_status TEXT CHECK (verification_status IN
                            ('verified','unable_to_verify','conflicting','blocked','not_applicable')),
    latency_ms          INTEGER,
    token_input         INTEGER,
    token_output        INTEGER,
    cost_usd            NUMERIC(10,6),
    failure_reason      TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS audit_events_request_id_idx   ON audit_events (request_id);
CREATE INDEX IF NOT EXISTS audit_events_physician_id_idx ON audit_events (physician_id);
CREATE INDEX IF NOT EXISTS audit_events_patient_uuid_idx ON audit_events (patient_uuid);
CREATE INDEX IF NOT EXISTS audit_events_created_at_idx   ON audit_events (created_at);

CREATE TABLE IF NOT EXISTS copilot_feedback (
    id                  BIGSERIAL PRIMARY KEY,
    request_id          UUID NOT NULL,
    physician_id        INTEGER NOT NULL,
    patient_uuid        UUID NOT NULL,
    rating              TEXT NOT NULL CHECK (rating IN ('helpful','not_helpful')),
    comment             TEXT,
    session_id          TEXT,
    encounter_id        INTEGER,
    verification_status TEXT,
    failure_reasons     TEXT[],
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS copilot_feedback_request_id_idx ON copilot_feedback (request_id);
CREATE INDEX IF NOT EXISTS copilot_feedback_created_at_idx ON copilot_feedback (created_at);
