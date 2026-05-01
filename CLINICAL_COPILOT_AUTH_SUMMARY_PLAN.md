# Clinical Co-Pilot Auth, Auto-Summary, and Readiness Plan

## Summary

Implement the Clinical Co-Pilot as a real SMART-on-FHIR embedded app, remove the OpenEMR drawer's dependency on `/demo/chat`, and make the drawer auto-open with a fresh deterministic patient summary. The access rule remains: a physician can access patients in their assigned panel through `patient_data.providerID` and patients on their schedule today through `openemr_postcalendar_events.pc_aid`.

The first implementation target is a safe, fast, production-shaped flow: OpenEMR launches the Co-Pilot with SMART EHR Launch, the agent validates the authenticated user token, enforces panel-or-schedule authorization on every request, and renders a source-backed summary without waiting for LLM prose.

## Key Changes

- Replace the OpenEMR drawer's `/demo/chat` call with real SMART-authenticated Co-Pilot calls.
- Register Co-Pilot as a confidential SMART app with launch URL `/smart/launch` and callback `/smart/callback`.
- Request only read-oriented scopes: `openid`, `fhirUser`, `launch`, `launch/patient`, and read-only `user/*` scopes for Patient, Observation, MedicationRequest, AllergyIntolerance, Condition, Encounter, and DocumentReference.
- Store the SMART access token server-side in the Co-Pilot service session; the browser receives only a secure session cookie, not the bearer token.
- Keep `/demo/*` only for explicitly labeled synthetic demos; never call it from the embedded OpenEMR drawer.

## Authenticated Summary Flow

- Add `GET /summary?patient_uuid=...&session_id=...`.
- Reuse the same principal resolution and `is_authorized_by_uuid()` path as `/chat`.
- Return deterministic structured JSON containing patient demographics, active medications, allergies, recent labs, vitals, conditions, encounter context, clinical-note context, gaps, citations, and latency metadata.
- Add Condition, Encounter, and DocumentReference tools before calling the pre-visit summary complete. Until then, return those sections as unavailable rather than silently omitting them.
- Render the summary server-side from retrieved FHIR and read-only workflow data, not from LLM prose.

## Drawer Behavior

- Keep the drawer auto-open behavior.
- On open, show a loading state, call `/summary`, then render the structured summary as the first Co-Pilot message.
- Label the initial card `Fresh chart summary` and show verification/source status.
- Change `Pre-visit brief` to refresh the deterministic summary instead of sending a free-text chat prompt.
- Send normal follow-up questions to `/chat` after the initial summary has loaded.
- Remove hardcoded `/demo/chat` usage from embedded OpenEMR assets.

## Authorization Rules

- Allow access when the patient is assigned to the physician through `patient_data.providerID`.
- Allow access when the patient is on the physician's schedule today through `openemr_postcalendar_events.pc_aid`.
- Filter schedule authorization so cancelled, deleted, invalid, or placeholder appointments do not grant access.
- Cache authorization by `(physician_id, OpenEMR date)` only.
- On cache miss before denial, refresh the panel and schedule authorization set.
- Audit authorization success and denial, summary requests, tool calls, gaps, verification status, and latency.

## Speed and Failure Handling

- Parallelize summary data fetches with bounded per-tool timeouts.
- Use deterministic summary rendering for the first patient-context response.
- Return partial summaries with explicit unavailable sections when one tool is slow or fails.
- Keep LLM use for follow-up chat only, not every dashboard open.
- Track total summary latency and per-tool latency in audit/observability data.

## Public Interfaces

- Add FastAPI SMART endpoints:
  - `GET /smart/launch`
  - `GET /smart/callback`
  - `GET /summary`
- Keep `POST /chat`, but require the SMART-authenticated session or a validated bearer token.
- Continue passing `patientUuid`, `pid`, and `agentBaseUrl` from OpenEMR into the drawer.
- Add a SMART launch/session bootstrap state so drawer requests authenticate against the Co-Pilot session instead of `/demo/chat`.

## Test Plan

- Unit test SMART launch and callback state validation.
- Unit test that token/session handling never exposes bearer tokens to drawer JavaScript.
- Unit test authorization for assigned panel patients, valid same-day scheduled patients, unrelated patients, cancelled appointments, unknown UUIDs, inactive users, and expired tokens.
- Unit test deterministic summary formatting for available data and explicit gaps.
- Integration test that an OpenEMR-authenticated physician opens the patient dashboard and receives a summary without `/demo/*`.
- Integration test assigned-patient success, same-day scheduled-patient success, and unrelated-patient 403 with no PHI.
- Integration test summary latency with mocked slow FHIR tools.
- Integration test audit rows for summary and chat flows.
- Eval regression that the embedded drawer never calls `/demo/chat`.
- Eval coverage for unauthorized access, medication/allergy completeness, and deterministic summary first-response latency.

## Assumptions

- SMART EHR Launch is the target auth path.
- Auto-open summary should be deterministic and fast, not LLM-generated.
- The physician access policy is assigned panel or valid appointment on today's schedule.
- `/demo/*` remains available only for synthetic demos and must be clearly separated from the embedded OpenEMR workflow.
- If Condition, Encounter, or DocumentReference tools are not finished in the first implementation pass, the summary must show those sections as unavailable rather than claiming completeness.
