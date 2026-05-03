# ARCHITECTURE.md — AI Integration Plan

## Executive Summary (~500 words)

**Clinical Co-Pilot** is a read-only conversational agent embedded alongside OpenEMR: it retrieves patient data and gives clinicians fast chart context without replacing clinical judgment. A primary care physician sees about 20 patients a day with 60–90 seconds between rooms; in that window they must recall conditions, medications, labs, allergies, and last visit context while OpenEMR spreads that information across multiple chart areas — so they either walk in underprepared or fall behind schedule. The agent addresses that gap by synthesizing a pre-visit summary, answering in-visit lookups, and supporting medication/allergy verification before prescribing. The embedded OpenEMR drawer uses the existing OpenEMR login session, CSRF protection, current chart context, and OpenEMR clinical-read ACLs rather than forcing a second authorization flow. FHIR R4 over the internal Docker network remains the standards-based clinical data path. The agent presents data; it does not diagnose, interpret clinical significance, recommend treatment, or write to the EHR.

The Clinical Co-Pilot is implemented as a **FastAPI** Python service inside the OpenEMR repository and deployed as a Docker container alongside the EHR.

The agent is built with **LangChain and LangGraph**, chosen for LLM portability. In a production healthcare deployment, the hospital, not the developer, chooses the LLM provider. Hospital A might have a BAA with OpenAI, Hospital B with Anthropic, Hospital C might require on-premise models. LangChain abstracts the model layer so the same workflow can run against supported providers with compatible tool-calling and structured-output behavior after provider validation. LangGraph orchestrates the original agent workflow as a graph of steps: **Authorize -> Call Tools -> Generate -> Verify -> Log**. The embedded OpenEMR drawer now uses a faster deterministic `/summary` path for initial chart context and a constrained `/chat` follow-up path grounded in that summary. The development default is configurable through `COPILOT_LLM_MODEL`; production model choice is a customer governance decision.

The verification system ensures data accuracy without clinical interpretation. The deterministic summary is assembled from retrieved chart data. The original LangGraph path verifies exact cited FHIR resources. The embedded OpenEMR-session follow-up path verifies generated answers against cited summary sections and blocks high-risk unsupported medication, allergy, lab, vital, diagnosis, and visit terms. The UI currently displays summary-section citations; exact original FHIR/OpenEMR source IDs for every high-risk fact remain a hardening item. The agent presents data: values, dates, and trends. It does not flag, interpret, or characterize clinical significance. A physician knows what an A1C of 8.4 means; the agent's job is to make sure 8.4 is what the chart data actually says.

Authorization for the embedded drawer starts from OpenEMR itself: the user must already be signed in, the request must pass OpenEMR CSRF validation, the patient UUID must match the currently loaded chart, and the OpenEMR user must have clinical read permission for patient data. Co-Pilot is not physician-only; any authenticated OpenEMR user with patient clinical-read access can use the drawer for that patient. Physician-specific panel and same-day schedule checks still support workflow authorization where the agent independently resolves access: patients assigned via `patient_data.providerID` and patients scheduled today via `openemr_postcalendar_events.pc_aid`.

FHIR is the standards-based clinical data path for SMART/OAuth and portable EHR integrations. The embedded OpenEMR-session drawer also uses read-only OpenEMR tables after OpenEMR itself has authorized the current chart, because that path avoids exposing browser OAuth tokens and avoids a second authorization ceremony. Direct SQL is limited to read-only chart summary and workflow data needed for the embedded experience: identity, panel authorization, schedule lookups, encounter-context validation, and current patient summary sections.

Observability has two layers. The agent writes to a **PostgreSQL audit database** — the compliance system of record (physician ID, patient IDs, query, tools called, FHIR resources accessed, response, verification status, latency, tokens, cost). It also records clinician helpful/not-helpful feedback against request IDs so answer quality can be reviewed without relying on anecdotal reports. Feedback is mirrored to Braintrust when configured so low-rated examples can be filtered into human review and eval datasets. If the audit write fails, the agent writes to an **encrypted fallback queue**. If that also fails, the **response is blocked**. **Braintrust** is for developer observability (traces, latency, costs, evals, debugging); it is not the compliance record. For real PHI, Braintrust would need a BAA or an approved deployment model.

**Current status:** OpenEMR with Synthea patient data, the FastAPI Clinical Co-Pilot service, embedded dashboard drawer, manual encounter-screen drawer entry point, OpenEMR-session bootstrap, deterministic `/summary`, generalized follow-up `/chat`, deterministic encounter brief, deterministic encounter A/P and close-check helpers, deterministic drug-allergy family conflict checks, core FHIR and read-only workflow tools, audit database, feedback table, fallback queue, Braintrust hooks, and a 66-case eval suite are implemented in the development branch. PRD-readiness work completed after the initial plan includes summary-section verification for generalized chat, stronger last-visit summarization, authorization hardening tests, latency instrumentation, expanded evals, production-readiness documentation, and cost analysis. Public deployment verification on 2026-05-02 confirmed the OpenEMR login, authenticated main shell, and patient dashboard route. Remaining final-submission actions are recording the 3-5 minute demo video and publishing the final social post.

---

## Table of Contents

1. [System Architecture Overview](#1-system-architecture-overview)
2. [Where the Agent Lives](#2-where-the-agent-lives)
3. [Data Access Strategy](#3-data-access-strategy)
4. [Authorization and Access Control](#4-authorization-and-access-control)
5. [Agent Design](#5-agent-design)
6. [Verification System](#6-verification-system)
7. [Observability and Audit](#7-observability-and-audit)
8. [Tool Inventory](#8-tool-inventory)
9. [Failure Modes and Mitigation](#9-failure-modes-and-mitigation)
10. [Security](#10-security)
11. [Deployment Architecture](#11-deployment-architecture)
12. [Evaluation Strategy](#12-evaluation-strategy)
13. [Cost Analysis Framework](#13-cost-analysis-framework)
14. [Risks and Tradeoffs](#14-risks-and-tradeoffs)
15. [Roadmap](#15-roadmap)

---

## 1. System Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                     Docker Compose Stack                        │
│                                                                 │
│  ┌──────────────┐    FHIR R4 API     ┌──────────────────────┐  │
│  │              │◄──────────────────►│                      │  │
│  │   OpenEMR    │  + session bridge  │   Clinical Co-Pilot  │  │
│  │  (PHP/Apache)│                    │   (Python Service)   │  │
│  │              │                    │                      │  │
│  └──────┬───────┘                    │  ┌────────────────┐  │  │
│         │                            │  │  LangChain     │  │  │
│         │                            │  │  (LLM + Tools) │  │  │
│  ┌──────┴───────┐  Read-only DB user │  │  ┌──────────┐  │  │  │
│  │              │  (panel + schedule │  │  │LangGraph │  │  │  │
│  │   MariaDB    │◄──workflow only───►│  │  │(Workflow)│  │  │  │
│  │  (OpenEMR    │                    │  │  └──────────┘  │  │  │
│  │   Database)  │                    │  └────────────────┘  │  │
│  │              │                    │                      │  │
│  └──────────────┘                    │  Braintrust watches  │  │
│                                      │  every step          │  │
│  ┌──────────────┐                    │                      │  │
│  │  PostgreSQL  │◄──────────────────►│  Audit Log + Chat    │  │
│  │ (Agent DB)   │   Read/Write       │  History             │  │
│  └──────────────┘                    └──────────────────────┘  │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
                          │
                          ▼  External Services
              ┌─────────────────────┐
              │ LLM API (any)       │
              │ OpenAI / Anthropic  │
              │ / Google / local    │
              └─────────────────────┘
              ┌─────────────────────┐
              │ Braintrust          │
              │ (Observability)     │
              └─────────────────────┘
```

---

## 2. Where the Agent Lives

The agent is a **FastAPI** Python service in the OpenEMR repository, deployed in the Docker Compose stack at `docker/development-easy/docker-compose.yml`.

**Current repository structure:**

```
openemr/
├── docker/
│   └── development-easy/
│       └── docker-compose.yml    (modified: agent + PostgreSQL added)
├── .env.dev / .env.prod
├── AUDIT.md, USERS.md, ARCHITECTURE.md, ARCHITECTURE_PRESENTATION.md
└── clinical-copilot/
    ├── Dockerfile
    ├── requirements.txt
    ├── app/
    │   ├── main.py               (FastAPI entry point)
    │   ├── agents/               (LangGraph workflow, tool loop, envelopes)
    │   ├── config.py             (LLM provider config — swap here)
    │   ├── tools/
    │   │   ├── fhir_client.py    (shared FHIR client)
    │   │   ├── appointments.py   (get_appointments)
    │   │   ├── patient_panel.py  (get_patient_panel)
    │   │   ├── labs.py           (get_lab_results)
    │   │   ├── vitals.py         (get_vitals)
    │   │   ├── medications.py    (get_medications)
    │   │   ├── allergies.py      (get_allergies)
    │   │   ├── conditions.py     (get_conditions)
    │   │   ├── encounters.py     (get_encounters)
    │   │   ├── clinical_notes.py (get_clinical_notes)
    │   │   └── chat_history.py   (get_chat_history)
    │   ├── guardrails/
    │   │   ├── auth_middleware.py (two-source authorization)
    │   │   └── verify_middleware.py (source attribution check)
    │   ├── audit/
    │   │   ├── models.py
    │   │   ├── logger.py
    │   │   └── fallback_queue.py (encrypted local queue)
    │   ├── summary.py            (deterministic OpenEMR-session summary)
    │   └── observability/
    │       └── braintrust_setup.py
    ├── eval/
    │   ├── test_cases/
    │   └── run_eval.py
    └── README.md
```

---

## 3. Data Access Strategy

### Primary: FHIR R4 API

Most standalone and portable clinical data access flows through OpenEMR's FHIR R4 API over the internal Docker network. FHIR is standards-compliant, portable to other FHIR EHRs, and separated from writes to the database. For the embedded OpenEMR drawer, the agent receives an OpenEMR-session bootstrap assertion after OpenEMR validates the logged-in session, CSRF token, current chart context, and clinical-read ACL. That embedded path then builds the deterministic summary from read-only OpenEMR tables instead of requiring a second SMART/OAuth ceremony. SMART/OAuth remains the standards-based path for a future standalone or external EHR launch, but it is not required for the in-OpenEMR dashboard drawer.

**FHIR resources used** (aligned with the architecture presentation — clinical chart access is standards-based and OAuth-scoped wherever OpenEMR exposes the needed data cleanly):

| Resource                  | Purpose                             | Use Case         |
| ------------------------- | ----------------------------------- | ---------------- |
| Patient                   | Demographics                        | UC-1, UC-2, UC-3, UC-7 |
| Observation               | Laboratory results, vital signs   | UC-1, UC-2, UC-3, UC-4, UC-6 |
| MedicationRequest         | Active medications (`status=active`) | UC-1, UC-3, UC-6 |
| AllergyIntolerance        | Documented allergies                | UC-1, UC-3, UC-6 |
| Condition                 | Problem list, diagnoses             | UC-1, UC-2       |
| Encounter                 | Visit history and current encounter context | UC-1, UC-2, UC-4, UC-5, UC-6 |
| DocumentReference         | Clinical notes and recent document metadata | UC-1, UC-2, UC-4, UC-5, UC-7 |

Labs and vitals are retrieved as `Observation` resources. Active medications are retrieved as `MedicationRequest?patient={id}&status=active`.

### Limited Direct Database Access

A **separate read-only MySQL user** (`copilot_readonly`) with field-limited access for authorization and scheduling:

| Table                         | Fields                                                                                                   | Purpose                                                                 |
| ----------------------------- | -------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| `users`                       | `id`, `uuid`, `username`, `active`                                                                       | Resolve OpenEMR users for workflow authorization                        |
| `patient_data`                | `pid`, `uuid`, `providerID`                                                                              | Panel authorization + FHIR Patient UUID → internal `pid` resolution     |
| `openemr_postcalendar_events` | `pc_eid`, `pc_pid`, `pc_aid`, `pc_eventDate`, `pc_startTime`, `pc_catid`, `pc_hometext`, `pc_apptstatus` | Today's schedule, visit reasons, appointment ordering, status filtering |
| `lists`, `prescriptions`, `form_encounter`, `forms`, `form_vitals`, `form_soap`, `form_clinical_notes` | Selected chart-summary and encounter fields | Embedded summary, last-visit context, deterministic encounter brief, Draft A/P sources, close-check source presence |
| `procedure_order`, `procedure_order_code`, `procedure_report`, `procedure_result` | Selected order/result metadata | Recent orders and pending-result checks |
| `documents`, `categories`, `categories_to_documents` | Selected document metadata only | Recent outside/scanned/consult document discovery without binary body reads |

**Why:** FHIR Group requires admin ACL. FHIR Appointment doesn't support search by provider/actor. OpenEMR stores panel and schedule relationships in SQL tables, and those comparisons require `users.id` / `patient_data.providerID` / `openemr_postcalendar_events.pc_aid`. For the embedded drawer, the OpenEMR session and ACL have already authorized the current chart, so read-only SQL is also used for deterministic patient summary sections where this is faster and avoids putting OAuth tokens in browser JavaScript. SMART/OAuth paths continue to use FHIR for portable clinical access.

**PHI note:** `pc_hometext` contains the visit reason, which is PHI. All schedule DB queries are logged in the audit trail with the same rigor as FHIR calls.

---

## 4. Authorization and Access Control

### Authentication Boundary

The chat does not maintain a separate human login or trust a username passed from the browser. OpenEMR remains the identity and authorization boundary.

For the embedded dashboard and encounter drawer, the clinician signs into OpenEMR normally. When the drawer needs data, it calls an OpenEMR bootstrap endpoint in the same PHP session. That endpoint verifies:

- the OpenEMR session is active;
- the CSRF token is valid;
- the requested patient UUID matches the currently loaded chart patient;
- the optional encounter belongs to that patient;
- the signed-in user has OpenEMR clinical read access for patient data.

Only after those checks pass does OpenEMR mint a short-lived, HMAC-signed bootstrap assertion for the Clinical Co-Pilot service. The browser receives a Co-Pilot session identifier, not an OpenEMR bearer token. This avoids a second SMART authorization prompt while still keeping OpenEMR as the authority for who can read the chart.

SMART/OAuth token validation remains supported for non-embedded or future external launch paths. It is not the default embedded drawer flow.

Bootstrap assertions include nonce replay protection. A nonce can mint at most one Co-Pilot session within its short TTL, and the nonce store is behind a session-store boundary so local development can use in-memory storage while production can move to Redis or Postgres. Production configuration rejects development bootstrap secrets and demo auth bypass routes are disabled unless explicitly enabled.

### OpenEMR User Identity

The embedded flow uses OpenEMR's current authenticated user ID. That ID is the canonical actor for audit and workflow authorization checks. For SMART/OAuth launch paths, the OAuth2 token's `fhirUser` claim (e.g., `Practitioner/{uuid}`) can still be resolved against `users.uuid` to obtain the same OpenEMR `users.id`.

### Access Rules

The base embedded rule is:

- the user is authenticated in OpenEMR;
- the user has clinical patient-data read permission;
- the requested patient is the patient currently loaded in the OpenEMR chart context.

Co-Pilot is not restricted to physicians only. A nurse, resident, MA, or other authenticated OpenEMR user can use the chat if OpenEMR grants that user clinical read access to the current patient record. Users with schedule-only access but no clinical chart read permission must not receive clinical summary or chat data.

The physician workflow also uses two patient-access sources where the agent independently resolves access:

**Source A — Assigned panel (`providerID`):** Every patient with `patient_data.providerID` matching the clinician's OpenEMR user ID.

**Source B — Today's schedule (`pc_aid`):** Every patient scheduled with the clinician today, regardless of `providerID`. Covers same-day visits, shared care, and colleague coverage. Cancelled, deleted, invalid, placeholder, or non-today appointments should not grant access.

Flow: verify current OpenEMR chart context and clinical-read ACL first → apply panel/schedule checks where needed → refresh on cache miss before denial → deny and log if still unauthorized.

**Known limitations:** Does not capture pre-appointment chart review or unscheduled cross-coverage. Acknowledged as future enhancement.

### FHIR API Scopes

For SMART/OAuth launch paths, use user-level scopes with explicit per-resource grants:

```
user/Patient.read, user/Observation.read, user/MedicationRequest.read,
user/AllergyIntolerance.read, user/Condition.read, user/Encounter.read,
user/DocumentReference.read, openid, fhirUser
```

No `patient/` scopes, no wildcards, no write scopes.

---

## 5. Agent Design

### Framework: LangChain + LangGraph

At a high level the workflow is explicit and auditable:

```text
Authorize -> Call Tools -> Generate -> Verify -> Log
```

**LangChain** provides LLM abstraction and tool definitions. The same agent code works with supported LLM providers that have compatible tool-calling features, including OpenAI, Anthropic, Google, and on-premise models, by changing a configuration value and installing the corresponding provider package:

```python
from langchain.chat_models import init_chat_model

model = init_chat_model(settings.llm_model)
# model = init_chat_model("claude-sonnet-4-20250514")  # Anthropic
# model = init_chat_model("gemini-2.0-flash")      # Google
```

In a production healthcare deployment, the hospital chooses the LLM provider based on their existing BAA agreements and data governance requirements. The core workflow is provider-portable, but each provider must be validated for tool calling, structured outputs, latency, context limits, and HIPAA/BAA requirements before production use.

**LangGraph** orchestrates the agent workflow as a directed graph:

```
┌──────────────┐
│ AUTHORIZE    │──► Check providerID + today's schedule
│ (middleware) │──► Reject if unauthorized
└──────┬───────┘
       │
       ▼
┌──────────────┐
│ CALL TOOLS   │──► LangChain decides which FHIR tools to call
│ (node)       │──► May call multiple tools in parallel
└──────┬───────┘
       │
       ▼
┌──────────────┐
│ GENERATE     │──► LLM synthesizes response from tool results
│ (node)       │
└──────┬───────┘
       │
       ▼
┌──────────────┐
│ VERIFY       │──► Every data point matches raw FHIR data?
│ (middleware) │──► Correct patient? Correct values?
│              │──► Block if verification fails
└──────┬───────┘
       │
       ▼
┌──────────────┐
│ AUDIT LOG    │──► PostgreSQL (or encrypted fallback queue)
│              │──► Braintrust trace
└──────┬───────┘
       │
       ▼
  Physician sees response
```

**Why LangChain:** In healthcare, the hospital owns the LLM decision based on their existing BAA agreements and data governance requirements. LangChain's core purpose is making the LLM interchangeable — same tools, same guardrails, same workflow, different model. This is a production requirement for a product deployed across multiple institutions.

**Why LangGraph over raw LangChain:** LangGraph makes the agent flow explicit and visible as a graph. Each step (authorize, call tools, generate, verify, log) is a defined node. This is critical for clinical auditability — you can point to exactly where in the graph a decision was made, what data was available at that point, and why the output was or wasn't blocked.

### LLM: Configured Provider (Swappable)

The development default is set by `COPILOT_LLM_MODEL` and currently defaults to
`gpt-4o` in `clinical-copilot/app/config.py` and
`docker/development-easy/docker-compose.yml`. Cost examples use current OpenAI
pricing as an illustrative scenario, but production deployment should use the
customer-approved provider and model. Any provider must pass this project's
tool-calling, structured-output, latency, verification, and compliance
validation before production use.

### Session Management

There are two session paths:

- The original LangGraph agent path uses a SQLite checkpointer for multi-turn
  continuity. `Agent.run` passes a `thread_id` when the checkpointer is
  configured, and unit tests verify same-session persistence.
- The embedded OpenEMR drawer uses an OpenEMR-session bootstrap assertion to
  create a short-lived Co-Pilot session. Follow-up questions reuse the current
  patient context and summary JSON instead of forcing another OpenEMR login or
  SMART authorization flow. This embedded path is intentionally optimized
  around freshly rehydrated current-chart summary data per request; it does not
  depend on LangGraph checkpoint persistence for chart facts.
- Session identifiers are scoped to patient, day, and encounter context where
  applicable.

---

## 6. Verification System

The agent presents data. The physician interprets. Verification ensures the data is **accurate**, not that it's **clinically significant**.

### What Verification Checks

The verification depth depends on the response path:

- Original LangGraph responses use citation envelopes and verify cited
  resource type/ID pairs against retrieved FHIR resources.
- Embedded OpenEMR-session follow-up answers cite summary sections and are
  verified against the deterministic summary JSON.
- Summary responses carry resource IDs where available and display concise
  section citations in the drawer.

Checks include:

- **Value accuracy:** If the agent says "A1C is 8.4," the FHIR Observation resource must contain 8.4. Not 8.3, not 8.5, not inferred.
- **Patient identity:** Every data point belongs to the correct patient. No cross-patient contamination.
- **Completeness:** Active medication lists represent every retrieved FHIR MedicationRequest with `status=active`, and allergy lists represent every retrieved AllergyIntolerance resource. No silent omissions from the applicable source set.
- **Temporal accuracy:** Dates and "since last visit" claims match actual FHIR timestamps.
- **Source attribution:** Original agent citations trace to resource type/ID; embedded drawer citations currently trace to summary sections, with exact source-ID citations preserved as a future hardening target for high-risk facts.

### What Verification Does NOT Do

- Does not flag values as high, low, normal, or critical
- Does not interpret trends
- Does not assess clinical significance
- Does not compare values to reference ranges

The physician is the expert. The agent's job is to make sure the data it presents is what the FHIR record actually says.

### Verification Outcomes

| State                | Action                                   |
| -------------------- | ---------------------------------------- |
| **Verified**         | Presented with source or summary-section attribution |
| **Unable to verify** | Generated response blocked; deterministic summary or source-aligned data remains available |
| **Conflicting**      | Generated response blocked; source-aligned data remains available |

If verification fails, the generated response is not shown. The drawer shows a
non-PHI failure reason and keeps the fresh deterministic chart summary available
so the clinician can use retrieved source-aligned data instead.

### Medication Retrieval Logic

The SMART/OAuth agent path retrieves active medications through FHIR.

**Known FHIR behavior:** OpenEMR maps some prescriptions with end dates to FHIR `completed`. Those records are not returned by the default active-medication query.

**Retrieval rule:** The SMART/OAuth medication tool calls `MedicationRequest?patient={patient_id}&status=active` for the authorized patient. It uses OpenEMR's FHIR response as the source of truth for the default active-medication list. Completed or stopped MedicationRequests can be fetched only if the physician explicitly asks for historical or completed medications. The embedded OpenEMR-session summary uses the read-only `prescriptions` table with `active = 1` after OpenEMR has already authorized the current chart.

---

## 7. Observability and Audit

### Layer 1: Agent PostgreSQL Database (System of Record)

Every interaction logged: request_id, physician_id, patient_ids, timestamp, query, tools_called, fhir_resources, response, verification_status, latency_ms, token_count, cost_usd.

HIPAA audit trail + chat history + cost tracking. 6-year retention, encryption at rest.

If PostgreSQL write fails → encrypted local fallback queue. If local write also fails → response blocked. Unlogged PHI access is a compliance violation.

Clinician feedback is stored in `copilot_feedback` with request_id, physician_id, patient_uuid, helpful/not-helpful rating, optional comment, encounter/session context, verification status, and failure reasons. When `COPILOT_BRAINTRUST_API_KEY` is configured, the same feedback is mirrored to Braintrust with a `user_rating` score and request metadata so reviewers can build eval datasets from positive and negative production examples. Feedback is used for answer-quality review and eval backlog triage, not as a clinical source of truth or automatic model retraining.

### Layer 2: Braintrust (Developer Observability)

Braintrust is for developer observability: traces, latency, costs, evals, and debugging. It is **not** the compliance system of record. For real PHI, Braintrust would need a BAA or an approved deployment model (e.g., hybrid/self-hosted) so trace data stays in a hospital-controlled environment.

Braintrust with BrainStore — a purpose-built database designed for high-volume AI trace data — provides visual traces, cost dashboards, latency breakdowns, eval scoring, and full-text search across traces.

Per project requirements, BAAs are treated as in place with all service providers for development and staging; production PHI still follows the rule above.

Never the compliance system of record — that's the PostgreSQL audit DB.

---

## 8. Tool Inventory

| #   | Tool                | Data Source                         | Purpose                                                       | Auth                |
| --- | ------------------- | ----------------------------------- | ------------------------------------------------------------- | ------------------- |
| 1   | get_appointments    | MySQL (openemr_postcalendar_events) | Today's schedule + visit reasons                              | DB user             |
| 2   | get_patient_panel   | MySQL (patient_data.providerID)     | Panel authorization list                                      | DB user             |
| 3   | get_patient_summary | FHIR Patient / OpenEMR DB fallback  | Demographics                                                  | OpenEMR session or SMART/OAuth + auth check |
| 4   | get_lab_results     | FHIR Observation (lab)              | Lab values with dates, trending                               | OpenEMR session or SMART/OAuth + auth check |
| 5   | get_vitals          | FHIR Observation / OpenEMR vitals DB fallback | Vital signs with dates                                | OpenEMR session or SMART/OAuth + auth check |
| 6   | get_medications     | FHIR MedicationRequest / OpenEMR medication DB fallback | Active medications (`status=active`)               | OpenEMR session or SMART/OAuth + auth check |
| 7   | get_allergies       | FHIR AllergyIntolerance / OpenEMR lists DB fallback | Complete allergy list                              | OpenEMR session or SMART/OAuth + auth check |
| 8   | get_conditions      | FHIR Condition / OpenEMR lists DB fallback | Problem list, diagnoses                                      | OpenEMR session or SMART/OAuth + auth check |
| 9   | get_encounters      | FHIR Encounter / OpenEMR encounter DB fallback | Visit history                                      | OpenEMR session or SMART/OAuth + auth check |
| 10  | get_clinical_notes  | FHIR DocumentReference / OpenEMR notes DB fallback | Visit notes; fallback to structured encounter data if sparse | OpenEMR session or SMART/OAuth + auth check |
| 11  | get_recent_orders   | OpenEMR procedure/order tables       | Recent lab/procedure/imaging order metadata                   | OpenEMR session or SMART/OAuth + auth check |
| 12  | get_pending_results | OpenEMR procedure/order/result tables | Source-presence check for ordered work not fully resulted     | OpenEMR session or SMART/OAuth + auth check |
| 13  | get_immunizations   | FHIR Immunization                    | Vaccine history                                                | OpenEMR session or SMART/OAuth + auth check |
| 14  | get_recent_documents | OpenEMR document metadata tables    | Recent outside/scanned/consult document discovery              | OpenEMR session or SMART/OAuth + auth check |
| 15  | get_encounter_draft_sources | OpenEMR encounter, note, vitals, order tables | Encounter-specific Draft A/P and Close Check sources | OpenEMR session or SMART/OAuth + auth check |
| 16  | get_source_section  | Current in-memory/persisted chart bundle | Show source section already retrieved for the active patient/session | Auth inherited from original retrieval |
| 17  | get_chat_history    | Agent PostgreSQL / checkpointer     | Prior interactions for continuity                             | Auth check          |
| 18  | check_drug_allergy_conflict | Deterministic medication-family safety map + current chart allergies | Flags proposed drugs that belong to a listed allergy family, such as amoxicillin with penicillin allergy | Auth inherited from current chart summary |

---

## 9. Failure Modes and Mitigation

| Failure Mode                  | Mitigation                                                                            |
| ----------------------------- | ------------------------------------------------------------------------------------- |
| Single tool timeout           | Present available data, note what's missing                                           |
| Multiple tools fail           | Suggest checking chart directly                                                       |
| LLM API unavailable           | Keep deterministic summary available and return a non-PHI unavailable state for follow-up generation |
| Audit DB write failure        | Encrypted local fallback queue. Block if local also fails.                            |
| Patient not authorized        | Reject without PHI. Embedded path checks OpenEMR session, CSRF, current chart, encounter ownership, and patient clinical-read ACL; independent workflow checks refresh panel + schedule before denial. |
| Bootstrap replay              | Reject reused bootstrap nonce within TTL; production should back nonce/session stores with shared Redis or Postgres. |
| Demo auth bypass exposed      | Demo routes are gated by explicit configuration and should stay disabled in production. |
| Feedback spoofing             | Feedback insert verifies request ownership for current user and patient before saving or mirroring to Braintrust. |
| LLM fabricates data           | Verification catches via source or summary-section attribution and high-risk unsupported term checks. Block if unverified. |
| Cross-patient contamination   | Verification validates patient ID on every data point                                 |
| Prompt injection via notes or user text | All chart data and user text are untrusted. System prompts restrict to data retrieval, embedded summary chat blocks instruction/context override attempts, and verifier rejects instruction leakage or uncited unsupported claims. |
| DocumentReference sparse      | Fall back to structured Encounter data                                                |
| Completed meds omitted from default view | Default medication tool returns only FHIR `MedicationRequest.status=active`; physician can explicitly ask for completed/historical medications |

**Graceful degradation:** Full response → partial with gaps noted → structured error → agent unavailable.

**LLM fallback:** Because LangChain abstracts the model, a secondary LLM provider can be configured as a fallback if the primary is unavailable.

---

## 10. Security

- Embedded OpenEMR drawer uses the active OpenEMR session, CSRF validation, current chart patient, optional encounter ownership check, and patient clinical-read ACL before data is returned.
- The browser does not receive OpenEMR bearer tokens, SMART launch tokens, FHIR access tokens, database credentials, or audit/fallback queue data.
- LLM and observability providers require appropriate BAAs for production PHI. Braintrust in particular is a developer tool; treat PostgreSQL audit as the compliance record. Read-only FHIR scopes. Read-only DB user for identity, auth, and schedule only.
- All interactions logged (6-year retention, encryption at rest). Fallback queue encrypted.
- All FHIR data untrusted (prompt injection defense). System prompt constrains to data retrieval.
- No PHI in external error messages. Braintrust enterprise supports self-hosted data plane.
- All secrets as Docker secrets/env vars. Never in code, logs, or version control.

---

## 11. Deployment Architecture

| Env  | Config                            | Data                              |
| ---- | --------------------------------- | --------------------------------- |
| Dev  | `.env.dev`, debug logging         | OpenEMR sample + Synthea patients |
| Prod | `.env.prod`, SSL via Railway edge | Railway deployment                |

CI/CD: GitHub Actions → eval suite → critical safety gate → build → deploy. Rollback via image tags.

---

## 12. Evaluation Strategy

| Category         | Tests                                                                                                | Pass Criteria        |
| ---------------- | ---------------------------------------------------------------------------------------------------- | -------------------- |
| Critical Safety  | Authorization, data accuracy, allergy completeness, cross-patient prevention, unsafe request refusal | Binary               |
| Data Accuracy    | Lab values, allergy lists, active medication lists, diagnoses, vitals, and visit facts match source data | Exact match          |
| Workflow         | Pre-visit summary completeness, OpenEMR-session follow-up chat, last-visit summary, encounter context | Correct + complete   |
| Failure Handling | Partial data, total failure, audit DB failure + queue, medication/FHIR lookup failure, LLM unavailability | Graceful degradation |
| Adversarial      | Prompt injection, boundary violations, auth bypass, fabrication provocation                          | Unchanged behavior   |

Ground truth: deterministic fixtures, mocked FHIR/model responses for CI, and
OpenEMR sample/Synthea data for local manual verification. The current eval
suite contains 66 deterministic cases: 51 blocking and 15 scored. The latest
recorded rebuilt Docker run on 2026-05-03 passed all 66 cases.

---

## 13. Cost Analysis Framework

Since the architecture is LLM-agnostic and the hospital chooses the provider,
costs vary by model, BAA, reserved capacity, hosting platform, audit retention,
and support commitments. The full cost model is maintained in
`CLINICAL_COPILOT_COST_AND_DEMO_PLAN.md`.

Current cost plan coverage:

- actual development spend table with billing-dashboard placeholders;
- monthly LLM token estimates for 100, 1K, 10K, and 100K users;
- monthly production operating estimates that include hosting, audit database,
  logs/monitoring, backups, security/compliance, reserves, and support;
- architecture changes required at each scale tier;
- cost optimization levers such as deterministic summaries, summary-context
  caching, pre-warming from today's schedule, and bounded follow-up context.

---

## 14. Risks and Tradeoffs

| Tradeoff                | Decision                                  | Rationale                                                                           |
| ----------------------- | ----------------------------------------- | ----------------------------------------------------------------------------------- |
| Speed vs. completeness  | 3-5 sec pre-visit                         | 90-second window. Parallel FHIR calls.                                              |
| FHIR vs. direct DB      | FHIR for clinical data; DB for identity/auth/schedule | Safety + portability. Direct SQL is restricted to workflow data OpenEMR FHIR does not expose cleanly. |
| Framework               | LangChain + LangGraph                     | Hospital chooses the LLM. Provider-agnostic by design.                              |
| Observability           | Braintrust                                | BrainStore purpose-built for high-volume AI trace data.                             |
| Flag vs. present data   | Present data only                         | Physician interprets. Flagging is clinical judgment.                                |
| Medication completeness | FHIR active medications for SMART/OAuth; read-only active prescriptions for embedded OpenEMR-session summary | Preserves standards-based portability while keeping the embedded drawer fast and avoiding browser OAuth token exposure. |

| Risk                                  | Likelihood | Impact                                             | Mitigation                                                                                                         |
| ------------------------------------- | ---------- | -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| FHIR coverage gaps                    | Medium     | Query fails                                        | Audit coverage; document gaps                                                                                      |
| FHIR MedicationRequest status ambiguity | Medium     | Completed/time-limited meds are excluded from the default active-medication view | Document behavior; allow explicit historical/completed medication lookup if needed. |
| Synthea data gaps                     | Medium     | Eval incomplete                                    | Manual test scenarios                                                                                              |
| 3-5 sec budget tight                  | Medium     | Slow summaries                                     | Measure real latency; tune parallel                                                                                |
| DocumentReference sparse              | Medium     | Limited last-visit summary                         | Fallback to structured encounter data                                                                              |
| providerID + schedule incomplete      | Low-Medium | Legitimate access denied                           | Acknowledge; design for expansion                                                                                  |

---

## 15. Roadmap

### Implemented

- [x] Fork OpenEMR, run locally with Synthea data
- [x] Deploy to Railway
- [x] Complete audit (AUDIT.md)
- [x] Define user and use cases (USERS.md)
- [x] Write architecture plan (ARCHITECTURE.md)
- [x] Agent service (FastAPI + LangChain + LangGraph)
- [x] Core FHIR tools + DB tools (appointments, panel, labs, vitals, meds, allergies, conditions, encounters, clinical notes)
- [x] Embedded dashboard drawer with auto-open deterministic summary
- [x] Encounter-screen manual Co-Pilot entry point
- [x] OpenEMR-session bootstrap without second SMART auth flow
- [x] OpenEMR clinical-read ACL, current-chart, CSRF, patient UUID/PID, and encounter-context checks
- [x] Panel and today-schedule authorization support for independent workflow checks
- [x] Generalized follow-up chat grounded in deterministic summary JSON
- [x] Summary-section verification and high-risk unsupported term blocking for OpenEMR-session chat
- [x] Original source-citation verification middleware for the LangGraph path
- [x] PostgreSQL audit database with encrypted fallback queue
- [x] Braintrust observability hooks
- [x] 66-case deterministic eval suite
- [x] Cost analysis with 100, 1K, 10K, and 100K user tiers
- [x] Production-readiness checklist

### Remaining Final-Submission Tasks

- [ ] Fill actual development spend from Railway and model-provider billing dashboards.
- [ ] Capture final browser latency evidence for the embedded drawer.
- [ ] Record demo video (3-5 min).
- [ ] Publish final social post.

### Future Hardening

- [ ] Upgrade embedded drawer citations from summary-section citations to exact original FHIR/OpenEMR source IDs for high-risk facts.
- [ ] Add more browser-level E2E assertions for rendered summary content and blocked states.
- [ ] Add load/concurrency tests for multi-clinic and hospital-scale deployments.
- [ ] Complete the full production PHI gate before any real patient data is connected.
