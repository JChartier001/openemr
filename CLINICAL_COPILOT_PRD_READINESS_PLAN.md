# Clinical Co-Pilot PRD Readiness Plan

## Purpose

This document captures the remaining work needed to make Clinical Co-Pilot defensible against the AgentForge PRD after the OpenEMR drawer, OpenEMR-session bootstrap, auto-summary, and generalized follow-up chat work.

The PRD's core bar is not a flashy demo. It is a fast, secure, source-grounded clinical agent embedded in OpenEMR that helps a clinician recall patient context in the 60-90 seconds between rooms without hallucinating, leaking data, or silently failing.

## Current State

Implemented or partially implemented:

- OpenEMR dashboard drawer is embedded and auto-opens in patient context.
- Encounter screen has a Co-Pilot entry point with encounter context.
- Drawer no longer depends on `/demo/chat` for the OpenEMR workflow.
- OpenEMR-session bootstrap allows the signed-in OpenEMR user to connect without a second SMART authorization flow.
- Bootstrap enforces CSRF, patient chart context, OpenEMR patient clinical-read ACL, and patient UUID/PID consistency.
- E2E ACL coverage verifies a clinical-read user sees Co-Pilot while the seeded receptionist/scheduling-only user does not receive Co-Pilot context, drawer, or toggle.
- Summary flow retrieves patient demographics, medications, allergies, labs/vitals, conditions, encounters, and note context.
- Initial summary is deterministic and source-backed.
- Follow-up chat now uses the current patient summary JSON to answer arbitrary clinician questions instead of routing through hardcoded intents.
- Audit, fallback queue, Braintrust hooks, evals, and core verification middleware exist from the earlier agent build.

Important caveat:

- The generalized OpenEMR-session chat path is grounded in the deterministic summary JSON and verifies cited summary sections before returning generated prose. It now blocks high-risk unsupported medication, allergy, lab, vital, diagnosis, and visit terms even when the model cites a valid section. Citations remain summary-section citations, not exact original FHIR/OpenEMR source IDs.

## PRD Traceability

### Authorization and Access Control

PRD requirement: the system must know who is asking and enforce appropriate access.

Current direction:

- Trust OpenEMR as the active identity and session boundary for embedded use.
- Use OpenEMR ACL checks for patient-data read access.
- Require the requested patient to match the currently loaded chart context.
- Continue supporting panel-or-today-schedule authorization where the agent performs independent patient access checks.

Remaining gaps:

- If OpenEMR role templates change, keep the seeded receptionist/scheduling-only E2E fixture aligned with the intended no-clinical-read permission set.

### Verification and Trust

PRD requirement: every claim must trace to source data and unsupported claims must not reach the user.

Current direction:

- Deterministic summary is assembled from retrieved source data.
- General chat is constrained to answer from the summary JSON only.
- General chat verifies cited summary sections and blocks high-risk unsupported terms in generated answers.
- Existing agent verification middleware verifies structured citation envelopes in the original LangGraph flow.

Remaining gaps:

- Continue broadening claim verification for nuanced paraphrases and multi-section answers.
- Upgrade summary-section citations to exact original FHIR/OpenEMR source IDs for high-risk facts.

### Speed Versus Completeness

PRD requirement: useful answers in seconds, with uncertainty communicated when data is missing or slow.

Current direction:

- Initial summary avoids LLM prose and should be faster than a full agent loop.
- Summary tools can return gaps instead of silently omitting missing sections.
- FHIR client has bounded timeouts.
- Drawer records client-side summary latency fields for debugging without rendering timing metadata in clinician-facing responses.
- Partial-data language is visible only when sections fail or are unavailable.

Remaining gaps:

- Measure real drawer latency from browser open to first useful content.
- Measure `/summary` total latency and per-tool latency in the local OpenEMR stack.
- Consider progressive rendering: show patient identity and visit context first, then fill medications, allergies, labs, diagnoses, and last visit as each section returns.

### Data Security and HIPAA Thinking

PRD requirement: PHI handling must be deliberate around storage, transmission, logging, and LLM providers.

Current direction:

- Synthetic data only.
- Audit DB is separate from Braintrust developer observability.
- Tokens are not intentionally exposed to drawer JavaScript in the OpenEMR-session flow.
- OpenEMR session bootstrap avoids an extra browser OAuth token flow.
- Embedded dashboard and encounter drawer context no longer includes SMART launch tokens, FHIR issuer launch parameters, or OpenEMR bearer tokens.
- Production readiness requirements are documented in `CLINICAL_COPILOT_PRODUCTION_READINESS.md`.

Remaining gaps:

- None identified for the current synthetic-data development branch. Production PHI launch still requires completing the gate in `CLINICAL_COPILOT_PRODUCTION_READINESS.md`.

### Failure Modes

PRD requirement: tool failures, missing records, and unexpected model behavior must degrade predictably.

Current direction:

- Summary gaps exist.
- Audit fallback exists.
- Verification fallback exists in the original agent path.
- Unit coverage now verifies FHIR/tool timeout gap handling, empty medication list, empty allergy list, empty note fallback, and missing last encounter behavior.
- The drawer now marks partial summaries with a visible `PARTIAL` badge and plain-language missing-section message while still rendering available sections.
- The drawer now maps expired session, denied access, and agent 5xx responses to concise non-PHI blocked states instead of raw HTTP bodies.
- LLM follow-up generation failure now returns a non-PHI unavailable state while preserving the deterministic fresh summary.
- OpenEMR-session follow-up chat preserves summary gaps through verified answers and LLM-failure responses.

Remaining gaps:

- Continue improving partial-data wording for unusual upstream failure combinations discovered in manual testing.

## Implementation Plan

### Phase 1 - Documentation Alignment

Goal: make the written architecture match the actual product direction.

- Update `ARCHITECTURE.md` to describe OpenEMR-session bootstrap as the embedded auth path.
- Keep SMART/OAuth as a standards-based future or external launch path, not the required dashboard path.
- Update `CLINICAL_COPILOT_AUTH_SUMMARY_PLAN.md` or supersede it with a note pointing to this PRD readiness plan.
- Add a short auth decision record explaining why a signed-in OpenEMR user should not see a second authorization flow.

Validation:

- Docs clearly state the active embedded auth path.
- Docs clearly state the access rule: current chart context plus clinical read ACL, with panel-or-today-schedule checks where the agent independently resolves patient access.

### Phase 2 - Claim-Level Verification for General Chat

Goal: arbitrary clinician questions without hardcoded intents and without unverified facts.

- Make the summary-answer model return a structured response containing prose plus cited summary-source references.
- Verify cited references against the summary JSON before returning the answer.
- Add fallback behavior when the model cites unknown data or states unsupported facts.
- Return answer-specific citations to the drawer.
- Preserve the deterministic summary fallback when the LLM is unavailable.

Validation:

- Unit tests for supported facts, unsupported facts, fabricated meds, fabricated allergies, fabricated labs, and empty source sections.
- Eval cases for arbitrary phrasing such as "What happened last time?", "What changed?", "Any medication concerns?", and "What is the A1C trend?"

### Phase 3 - Last Visit and Encounter Quality

Goal: make "last visit summary" useful rather than a visit-history dump.

- Identify the latest clinically meaningful encounter for the current patient.
- Prefer meaningful note text when available.
- Fall back to structured encounter data, diagnoses, reason, procedures, and linked observations when note text is sparse.
- In encounter context, bias the answer toward the active encounter while still allowing longitudinal questions.

Validation:

- Unit tests for note present, note empty, multiple encounters, and active encounter context.
- Manual dashboard and encounter-screen tests asking "What was the last visit about?" and "Summarize this encounter."

### Phase 4 - Authorization Hardening

Goal: prove the drawer only returns data to users OpenEMR says can read patient clinical data.

- Add tests for OpenEMR ACL read permission success and denial.
- Add tests for physician assigned-panel access.
- Add tests for today-schedule access.
- Add tests proving schedule-only users cannot read clinical summaries without patient-data read ACL.
- Add cancelled/no-show/deleted/placeholder appointment filtering tests.

Validation:

- Unauthorized requests return 403 without PHI.
- Drawer shows a concise non-PHI blocked state.
- Audit records access denials.

### Phase 5 - Latency and UX Readiness

Goal: make the 90-second workflow feel fast.

- Instrument drawer open to first rendered summary.
- Track `/summary` total latency and per-section latency.
- Add partial rendering or section-level loading if full summary regularly exceeds the target.
- Keep LLM out of the initial auto-open summary path.
- Record refresh/latency metadata for debugging, but do not show timing metadata in clinician-facing chat responses.

Validation:

- Local measurements recorded in `clinical-copilot/README.md` or a new latency report.
- First useful content target: under 1 second when possible.
- Full summary target: 3-5 seconds.
- Follow-up chat target: under 5 seconds for common questions.

### Phase 6 - Eval, Cost, and Submission Readiness

Goal: satisfy the PRD's final deliverables and make regressions visible.

- Add eval cases for authorization, source grounding, missing data, arbitrary clinician questions, and last-visit summaries.
- Add a cost analysis for 100, 1K, 10K, and 100K users.
- Include assumptions: visits per user per day, summaries per visit, follow-up questions per visit, token volume, model choice, caching, and infra costs.
- Create a final demo script that shows dashboard summary, arbitrary follow-up, encounter context, blocked unauthorized access, and partial-data behavior.

Validation:

- Blocking eval suite passes. Current rebuilt Docker run: 28 blocking tests passed, 8 scored tests passed.
- Cost analysis exists in `CLINICAL_COPILOT_COST_AND_DEMO_PLAN.md` with 100, 1K, 10K, and 100K user tiers.
- Demo flow maps directly to the PRD use cases.

## Suggested Next Work Order

1. Documentation alignment.
2. Claim-level verification for generalized chat.
3. Last-visit summary quality.
4. Authorization hardening tests.
5. Latency instrumentation and UI polish.
6. Final eval/cost/demo deliverables.

## Open Decisions

### 1. Citation Depth for Follow-Up Answers

Decision:

- Use summary-section citations for the near-term implementation.
- When the clinician asks an arbitrary follow-up question, the answer should cite the summary section that supports it, such as `summary.medications`, `summary.allergies`, `summary.conditions`, `summary.recent_labs`, or `summary.recent_encounters`.
- Do not require every generated follow-up answer to expose exact original FHIR/OpenEMR resource IDs in the UI yet.

Why this matters:

- Summary-section citations are simpler and faster to implement. For example, an answer about medications could cite `summary.medications`.
- Original source citations are more defensible. For example, the same answer could cite the exact `MedicationRequest` resource ID, condition ID, encounter ID, or note ID behind the claim.
- The PRD's trust requirement points toward original source citations for clinical facts, but carrying those IDs through every summary transformation adds implementation complexity.

Implementation direction:

- Preserve original source IDs inside the summary data model where they already exist or can be carried without major refactor.
- Let the UI display concise section-level citations by default.
- Backend verification should confirm the generated answer is supported by the cited summary sections.
- For facts without a precise source ID, cite the closest available structured source and mark the gap explicitly.
- A future hardening pass can upgrade section-level citations to exact FHIR/OpenEMR source citations for high-risk facts such as medications, allergies, lab values, and diagnoses.

### 2. Progressive Rendering Versus Single Summary Message

Decision:

- Keep the current single-message summary for now.
- The drawer should show one coherent chart brief after the summary request completes instead of rendering each section independently as it loads.

Why this matters:

- A single summary message is simpler and reads like a coherent chart brief, but the physician waits for the slowest data source.
- Progressive rendering gives faster first useful content. Patient identity, visit reason, allergies, and medications may appear quickly while labs, notes, or encounter context continue loading.
- Progressive rendering needs clearer UI states so the physician understands which sections are complete, still loading, or unavailable.

Implementation direction:

- Add latency instrumentation first.
- Move to progressive section rendering only if real measurements show the full summary regularly misses the 3-5 second target.

### 3. Non-Physician Users With Patient Read Access

Decision:

- Co-Pilot should not be restricted to physicians only.
- If an authenticated OpenEMR user has clinical read permission for the patient record, they should be allowed to use the chat for that patient.
- The authorization model should be role-aware, but the core gate is patient-data read access plus current patient context, not the user's job title.

Implementation note:

- Physician panel and same-day schedule rules remain useful for physician-specific workflow checks.
- They should not be the only access path for users who legitimately have OpenEMR read access to the chart.
- Users with schedule-only access but no clinical chart read permission should not receive clinical summary or chat data.

### 4. Encounter Screen Auto-Open

Decision:

- Keep Encounter screen Co-Pilot manual.
- The encounter workflow is more interrupt-sensitive than the dashboard; the physician may be documenting and may not need the drawer open.
- The control should remain visible and available when help is needed.
