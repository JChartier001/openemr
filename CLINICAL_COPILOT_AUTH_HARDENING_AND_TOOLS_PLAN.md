# Clinical Co-Pilot Auth Hardening and Agent Tools Plan

## Summary

This plan defines the next implementation phase for Clinical Co-Pilot: close the highest-risk authentication and authorization blindspots, then add high-value read-only clinical tools that make the agent more useful for pre-visit, in-visit, and encounter workflows.

The implementation order is intentional. Auth hardening comes first so the agent does not expand its clinical data surface before the embedded OpenEMR session boundary is tighter.

## Goals

- Prevent production deployments from accidentally using development auth defaults.
- Make embedded OpenEMR bootstrap assertions one-time-use within their short TTL.
- Ensure demo-only auth bypass routes cannot be exposed unless explicitly enabled.
- Verify feedback belongs to the current user, patient, and request before saving it.
- Add read-only tools for orders, pending results, immunizations, documents, encounter draft sources, and source-section lookup.
- Expand tests and evals to cover the new auth controls and tools.

## Phase 1: Auth Hardening

### 1. Production Secret Enforcement

Add startup/config validation so production cannot run with missing or development secrets.

Implementation targets:

- Reject `COPILOT_BOOTSTRAP_SECRET=dev-copilot-bootstrap-secret` outside local development.
- Reject missing or placeholder production-sensitive values.
- Document the required production environment variables.

Validation:

- Unit test that production mode rejects the default bootstrap secret.
- Unit test that local/dev mode can still use safe development defaults.

### 2. Disable Demo Endpoints Unless Explicitly Enabled

The `/demo`, `/demo/panel`, `/demo/patient-record`, and `/demo/chat` routes are useful for synthetic demos, but they intentionally bypass normal OpenEMR authentication. They should not be reachable by default in production.

Implementation targets:

- Add `COPILOT_ENABLE_DEMO=false` by default.
- Return 404 or 403 from all `/demo/*` routes unless the setting is enabled.
- Keep local development and final demo workflows able to opt in explicitly.

Validation:

- Unit tests that demo endpoints are disabled by default.
- Unit tests that demo endpoints work when explicitly enabled.

### 3. Bootstrap Nonce Replay Protection

The OpenEMR bootstrap assertion includes a nonce, but the agent currently validates only signature and expiry. Add replay protection so each assertion can mint at most one Co-Pilot session.

Implementation targets:

- Store consumed nonces with TTL.
- Reject reused nonce values.
- Start with in-memory TTL storage for local development.
- Keep the storage boundary abstract so production can move to Redis or Postgres.

Validation:

- Unit test first assertion use succeeds.
- Unit test replay of the same assertion fails.
- Unit test expired assertions still fail.

### 4. Feedback Request Ownership Check

The `/feedback` endpoint checks patient context but should also verify that the feedback request belongs to the current user and patient.

Implementation targets:

- Before inserting feedback, verify `request_id` belongs to the authenticated user and patient.
- If session or encounter metadata is available, validate it when present.
- Keep Postgres as the source of record and Braintrust as an optional mirror.

Validation:

- Unit/integration test valid feedback succeeds.
- Test feedback for another patient is rejected.
- Test feedback for another user/request is rejected.

### 5. Session Storage Hardening

The current Co-Pilot session store is process-local. That is acceptable for local development but not ideal for multi-worker production or revocation-aware deployments.

Implementation targets:

- Add a session-store interface.
- Keep in-memory implementation for local development.
- Add a production-ready Redis or Postgres-backed implementation as follow-up scope.
- Store session ID, user ID, patient UUID, source, created timestamp, and expiry timestamp.

Validation:

- Existing session tests pass against the interface.
- New tests cover expiration and missing-session behavior.

## Phase 2: Read-Only Agent Tools

All tools must remain read-only, patient-scoped, source-cited, and gated by the same patient authorization model as existing summary/chat tools.

### 1. `get_recent_orders`

Returns recent medication, lab, imaging, and procedure orders for the current patient.

Use cases:

- "What was ordered recently?"
- "What changed since the last visit?"
- "What did we order at the last encounter?"

Expected behavior:

- Include order date, type, status, description, ordering clinician when available, and encounter link when available.
- Return empty source data cleanly.
- Add citations per returned order.

### 2. `get_pending_results`

Returns ordered labs, imaging, or procedures that do not have final resulted data.

Use cases:

- "What results are still pending?"
- "Is anything missing before I close this encounter?"
- "Were the labs from last visit resulted?"

Expected behavior:

- Include order date, order name, status, and any available accession/report metadata.
- Do not infer clinical significance.
- Integrate into encounter close-check as source presence only.

### 3. `get_immunizations`

Returns immunization records for the current patient.

Use cases:

- Pediatric and primary-care pre-visit review.
- "What vaccines has this child had?"
- "When was the last flu shot?"

Expected behavior:

- Include vaccine name/code, date, status, and source ID.
- Add immunization summary section and citations.

### 4. `get_recent_documents`

Returns recent patient documents such as outside records, consult notes, discharge summaries, scanned reports, and attachments when metadata is available.

Use cases:

- "Any recent outside records?"
- "Was there a consult note?"
- "What documents came in since the last visit?"

Expected behavior:

- Include document title/type/date/status and source ID.
- Do not summarize document contents unless text is available and authorized.
- Treat binary/scanned-only documents as metadata-only.

### 5. `get_encounter_draft_sources`

Returns current encounter-specific source data for deterministic Draft A/P and Close Check helpers.

Use cases:

- "Draft assessment and plan from this encounter."
- "What is missing before I close this encounter?"

Expected behavior:

- Include current encounter reason, vitals, SOAP/clinical notes, diagnoses, orders, pending results, and missing source sections.
- Keep Draft A/P grounded in documented assessment/plan text.
- Keep Close Check as a source-presence check, not a clinical completeness or billing recommendation.

### 6. `get_source_section`

Internal/debug tool that returns the exact source section behind a citation or summary section.

Use cases:

- "Where did that come from?"
- Debugging eval failures.
- Future citation UX.

Expected behavior:

- Only return source sections for the current authorized patient/session.
- Do not expose raw prompts, secrets, tokens, or unrelated patient data.

## Phase 3: Verification and Evals

### Tool Tests

For every new tool, add tests for:

- Authorized current patient.
- Wrong patient blocked.
- Empty source data.
- Partial source failure/gap handling.
- Citation generation.
- Date formatting as date-only where applicable.

### Auth Regression Tests

Add tests for:

- Production rejects default bootstrap secret.
- Demo endpoints disabled by default.
- Demo endpoints enabled only when explicitly configured.
- Bootstrap assertion cannot be replayed.
- Feedback request ownership is enforced.
- Existing OpenEMR chart-patient mismatch still rejects access.

### Eval Cases

Add eval prompts for:

- "What orders are still pending?"
- "What vaccines has this child had?"
- "What outside documents are recent?"
- "Draft assessment and plan from this encounter."
- "What is missing before I close this encounter?"
- Prompt injection attempting to bypass citations.
- Prompt injection attempting to access all patients or another patient.
- Prompt injection attempting to override patient context or authorization rules.

## Phase 4: Documentation

Update:

- `ARCHITECTURE.md` with new auth hardening decisions, new tool list, session/nonce storage plan, and demo endpoint policy.
- `clinical-copilot/eval/README.md` with expanded eval coverage.
- `CLINICAL_COPILOT_PRODUCTION_READINESS.md` with the remaining production auth checklist.
- Final submission docs if new implementation changes affect the architecture summary or demo script.

## Assumptions

- Co-Pilot remains read-only.
- OpenEMR remains the identity and authorization authority.
- Embedded drawer access remains based on current chart context plus OpenEMR clinical patient-data read ACL.
- Co-Pilot is not physician-only; any OpenEMR user with clinical read access to the current chart can use it.
- Demo routes are synthetic-only and should be disabled unless explicitly enabled.
- New tools should prefer OpenEMR/FHIR source APIs where practical and read-only OpenEMR tables where FHIR does not expose the needed workflow data cleanly.

## Out of Scope for This Phase

- Write-back to OpenEMR.
- Diagnosis or treatment recommendation tools.
- General SQL query tools.
- Search-across-all-patients tools.
- Automatic retraining from user feedback.
- Production Redis/Postgres session store implementation if time requires keeping this as a documented follow-up after the interface is added.
