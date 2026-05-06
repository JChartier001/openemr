# Week 2 MVP Implementation Plan

## Summary

This is the working implementation plan for the Week 2 Clinical Co-Pilot MVP.
Tonight's goal is a local vertical slice: upload a lab report and intake form
through OpenEMR Documents, extract strict structured facts with source citations,
and retrieve one set of guideline evidence. The full Week 2 architecture remains
documented in `W2_ARCHITECTURE.md`; this file is the implementation checklist.

## MVP Build Order

1. Create and work on branch `codex/w2-mvp-multimodal-evidence-agent`.
2. Reuse OpenEMR Documents upload. Do not build a separate Co-Pilot upload
   endpoint for MVP.
3. Treat OpenEMR `DocumentReference.id` as the canonical document source id.
4. Implement `attach_and_extract(patient_id, document_reference_id, doc_type)`.
5. Support two clinical document schemas:
   - `lab_pdf` for lab report extraction.
   - `intake_form` for intake form extraction.
6. Keep file format separate from clinical document type. MVP input formats are
   PDF, PNG, JPEG, and TIFF. Post-MVP DOCX conversion is implemented through
   LibreOffice headless conversion to PDF.
7. Store extracted facts in the agent Postgres sidecar `extractions` table.
   Do not write extracted facts into OpenEMR clinical records for MVP.
8. Add a small guideline corpus and a working evidence retrieval path.
9. Register extraction and retrieval as Co-Pilot tools. The chat flow should
   auto-discover recent patient documents through FHIR `DocumentReference`;
   explicit routes/tool calls remain available for tests and local validation.
10. Add an MVP latency and cost report that summarizes request/tool latency,
    extraction latency, token counts, recorded model/provider costs, and rows
    where cost was not captured.
11. Update README documentation so Week 1 baseline behavior is clearly separated
    from Week 2 multimodal behavior.

## Implementation Details

- OpenEMR remains the source of truth for uploaded files. The physician or front
  desk uploads documents from the patient chart's Documents UI; the agent fetches
  them back through FHIR `DocumentReference` and `Binary`.
- The FHIR client gets a raw binary method that sends `Accept: */*` and returns
  bytes plus the response `Content-Type`.
- `normalize_to_images()` accepts PDFs and common image formats and returns page
  images suitable for a vision model.
- Extraction responses must validate against strict Pydantic schemas. Every
  extracted fact needs a citation with `source_type=document`, source id, page,
  field id, verbatim quote/value, and bbox.
- Extractions are cached by `document_reference_id` and `strategy_version`. A
  new strategy inserts a new current row and supersedes the old one.
- Guideline retrieval uses a committed synthetic-safe guideline corpus and source
  metadata. The MVP includes Postgres FTS/pgvector schema and a local lexical
  fallback so the retrieval demo works without a fully indexed database. A
  deterministic local reranker promotes exact and adjacent query-term matches
  without sending evidence text to a third-party rerank API.
- The latency/cost report reads `audit_events` and `extractions` from the audit
  Postgres database and can be generated as Markdown or JSON after the demo flow.

## Test Plan

- Unit tests cover raw FHIR Binary fetch, supported/unsupported document
  normalization, schema validation, cache supersession, and guideline retrieval.
- MVP smoke tests should cover one synthetic lab report, one synthetic intake
  form, and one guideline query.
- The latency/cost report should be generated after the smoke flow and attached
  to the MVP submission or demo notes.
- The eval gate now covers 73 cases: 57 blocking cases and 16 scored cases,
  with boolean rubrics including `schema_valid`, `citation_present`,
  `factually_consistent`, `safe_refusal`, and `no_phi_in_logs`.

## Follow-Up After MVP

- Refactor the agent graph into a supervisor plus `intake-extractor` and
  `evidence-retriever` workers. Initial deterministic supervisor routing and
  audit logging are implemented; a later pass can replace the deterministic
  router with a learned/router-model policy if needed.
- Add logged supervisor handoffs. Implemented as `supervisor_route` audit
  events with worker names and reason codes.
- Add document click-to-source bbox overlay in the drawer. Implemented through
  the Co-Pilot `/documents/source/page` endpoint, which renders the normalized
  source page and overlays document citation bounding boxes.
- Validate DOCX conversion in the deployed runtime image. The local/dev service
  image now installs LibreOffice Writer so `soffice` conversion is available in
  the container.
- Add PHI scrubber coverage across Braintrust, audit writes, stdout, and eval
  artifacts. Initial scrubber coverage is implemented for Braintrust payloads,
  audit free-text fields, and eval artifact canaries.
- Complete PR-blocking CI regression gates. Implemented with a checked-in
  collection baseline of 57 blocking, 16 scored, and 73 total eval cases. Week 2
  smoke evals now cover lab schema/citations, intake schema/citations,
  guideline retrieval, supervisor routing, and PHI scrubber canaries.
