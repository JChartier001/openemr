# Clinical Co-Pilot Auth, Auto-Summary, and Readiness Plan

## Status Update

This plan captured the first auth/summary direction before local OpenEMR testing showed that an embedded drawer should use the user's existing OpenEMR session rather than forcing a second SMART authorization prompt.

Current embedded direction:

- OpenEMR remains the identity and authorization authority.
- The drawer uses an OpenEMR-session bootstrap endpoint, not SMART EHR Launch, for the dashboard and encounter flows.
- The bootstrap endpoint verifies the signed-in OpenEMR session, CSRF token, current chart patient, optional encounter ownership, and patient-data read ACL before creating a Co-Pilot session.
- SMART/OAuth remains a useful future path for standalone or external EHR launch, but it is no longer the target path for the embedded OpenEMR drawer.
- Remaining PRD-readiness work is tracked in `CLINICAL_COPILOT_PRD_READINESS_PLAN.md`.

## Summary

Implement the Clinical Co-Pilot as an OpenEMR-session-authenticated embedded drawer, remove the OpenEMR drawer's dependency on `/demo/chat`, and make the drawer auto-open with a fresh deterministic patient summary. The access rule starts with the current OpenEMR session, current chart context, and clinical patient-data read ACL. Physician panel and today-schedule checks remain available for workflow-specific authorization.

The first implementation target is a safe, fast, production-shaped flow: a user already signed into OpenEMR opens a patient chart, the drawer bootstraps a Co-Pilot session through OpenEMR after CSRF/chart/ACL checks, and the agent renders a source-backed summary without waiting for LLM prose.

## Key Changes

- Replace the OpenEMR drawer's `/demo/chat` call with OpenEMR-session-authenticated Co-Pilot calls.
- Add an OpenEMR PHP bootstrap endpoint that verifies the active session, CSRF token, current patient context, optional encounter context, and patient-data read ACL.
- Exchange the bootstrap assertion for a Co-Pilot service session; the browser receives only a Co-Pilot session ID, not an OpenEMR bearer token.
- Keep SMART/OAuth endpoints as a future/external launch path, not the required dashboard path.
- Keep `/demo/*` only for explicitly labeled synthetic demos; never call it from the embedded OpenEMR drawer.

## Authenticated Summary Flow

- Add `GET /summary?patient_uuid=...&session_id=...`.
- Reuse the same OpenEMR-session context and patient authorization path as `/chat`.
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

- Allow access when OpenEMR confirms the signed-in user has clinical patient-data read permission for the current chart patient.
- Do not restrict Co-Pilot to physicians only; any authenticated OpenEMR user with clinical read access to the patient can use it.
- Preserve physician workflow checks for patients assigned through `patient_data.providerID`.
- Preserve physician workflow checks for patients on today's schedule through `openemr_postcalendar_events.pc_aid`.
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

- Add FastAPI session and summary endpoints:
  - `POST /session/bootstrap`
  - `GET /summary`
- Keep `POST /chat`, but require an OpenEMR-session-authenticated Co-Pilot session or a validated bearer token for non-embedded paths.
- Continue passing `patientUuid`, `pid`, and `agentBaseUrl` from OpenEMR into the drawer.
- Add OpenEMR session bootstrap state so drawer requests authenticate against the Co-Pilot session instead of `/demo/chat`.

## Test Plan

- Unit test OpenEMR bootstrap assertion validation.
- Unit test that token/session handling never exposes bearer tokens to drawer JavaScript.
- Unit test authorization for OpenEMR patient-data read ACL success/denial, assigned panel patients, valid same-day scheduled patients, unrelated patients, cancelled appointments, unknown UUIDs, inactive users, and expired sessions.
- Unit test deterministic summary formatting for available data and explicit gaps.
- Integration test that an OpenEMR-authenticated physician opens the patient dashboard and receives a summary without `/demo/*`.
- Integration test assigned-patient success, same-day scheduled-patient success, and unrelated-patient 403 with no PHI.
- Integration test summary latency with mocked slow FHIR tools.
- Integration test audit rows for summary and chat flows.
- Eval regression that the embedded drawer never calls `/demo/chat`.
- Eval coverage for unauthorized access, medication/allergy completeness, and deterministic summary first-response latency.

## Assumptions

- OpenEMR-session bootstrap is the target embedded auth path.
- Auto-open summary should be deterministic and fast, not LLM-generated.
- The base embedded access policy is current chart context plus OpenEMR clinical patient-data read ACL.
- The physician workflow access policy also supports assigned panel or valid appointment on today's schedule.
- `/demo/*` remains available only for synthetic demos and must be clearly separated from the embedded OpenEMR workflow.
- If Condition, Encounter, or DocumentReference tools are not finished in the first implementation pass, the summary must show those sections as unavailable rather than claiming completeness.
