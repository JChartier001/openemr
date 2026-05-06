-- Migration for existing Week 1 audit DBs.

ALTER TABLE audit_events
    DROP CONSTRAINT IF EXISTS audit_events_event_type_check;

ALTER TABLE audit_events
    ADD CONSTRAINT audit_events_event_type_check CHECK (event_type IN (
        'request_started',
        'tool_call',
        'request_completed',
        'request_failed',
        'extraction_created',
        'extraction_replaced',
        'extraction_failed',
        'unsupported_format',
        'rag_retrieved',
        'supervisor_route'
    ));

