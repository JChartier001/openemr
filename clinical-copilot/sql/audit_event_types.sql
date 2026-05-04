-- Extends the audit_events.event_type CHECK constraint with the eight new
-- Week 2 event types (W2_ARCHITECTURE.md §9.2).
--
-- Run order: AFTER audit_init.sql (which created the original constraint
-- with four Week 1 event types). Idempotent: drops the existing constraint
-- by name and re-adds with the full combined list.
--
-- If/when we adopt Doctrine Migrations, this becomes a numbered migration.
-- For now it's a manual step in RAILWAY_DEPLOY.md.

ALTER TABLE audit_events
    DROP CONSTRAINT IF EXISTS audit_events_event_type_check;

ALTER TABLE audit_events
    ADD CONSTRAINT audit_events_event_type_check CHECK (event_type IN (
        -- Week 1 (existing)
        'request_started',
        'tool_call',
        'request_completed',
        'request_failed',
        -- Week 2 additions per W2_ARCHITECTURE.md §9.2
        'supervisor_route',
        'extraction_created',
        'extraction_replaced',
        'extraction_failed',
        'rag_retrieved',
        'rag_reranker_degraded',
        'unsupported_format',
        'extraction_high_cost'
    ));
