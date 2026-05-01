# ARCHITECTURE.md — AI Integration Plan

## Executive Summary (~500 words)

**Clinical Co-Pilot** is a read-only conversational agent embedded alongside OpenEMR: it retrieves patient data and gives clinicians fast chart context without replacing clinical judgment. A primary care physician sees about 20 patients a day with 60–90 seconds between rooms; in that window they must recall conditions, medications, labs, allergies, and last visit context while OpenEMR spreads that information across multiple chart areas — so they either walk in underprepared or fall behind schedule. The agent addresses that gap by synthesizing a pre-visit summary, answering in-visit lookups, and supporting medication/allergy verification before prescribing. The embedded OpenEMR drawer uses the existing OpenEMR login session, CSRF protection, current chart context, and OpenEMR clinical-read ACLs rather than forcing a second authorization flow. FHIR R4 over the internal Docker network remains the standards-based clinical data path. The agent presents data; it does not diagnose, interpret clinical significance, recommend treatment, or write to the EHR.

The Clinical Co-Pilot will be implemented as a **FastAPI** Python service inside the OpenEMR repository, deployed as a Docker container alongside the EHR.

The agent is built with **LangChain and LangGraph**, chosen for LLM portability. In a production healthcare deployment, the hospital — not the developer — chooses the LLM provider. Hospital A might have a BAA with OpenAI, Hospital B with Anthropic, Hospital C might require on-premise models. LangChain abstracts the model layer so the same workflow can run against supported providers with compatible tool-calling and structured-output behavior after provider validation. LangGraph orchestrates the agent workflow as a graph of steps — **Authorize → Call Tools → Generate → Verify → Log** — with built-in conversation memory via checkpointers. The default LLM is OpenAI GPT-5.2 (healthcare BAA available, deployed at major health systems), but the architecture is designed so the provider is the customer's choice.

The verification system ensures data accuracy without clinical interpretation. Every factual claim the agent makes must trace to a specific FHIR resource — the correct value, from the correct patient, with the correct timestamp. The agent presents data: values, dates, and trends. It does not flag, interpret, or characterize clinical significance. A physician knows what an A1C of 8.4 means — the agent's job is to make sure 8.4 is what the FHIR data actually says.

Authorization for the embedded drawer starts from OpenEMR itself: the user must already be signed in, the request must pass OpenEMR CSRF validation, the patient UUID must match the currently loaded chart, and the OpenEMR user must have clinical read permission for patient data. Co-Pilot is not physician-only; any authenticated OpenEMR user with patient clinical-read access can use the drawer for that patient. Physician-specific panel and same-day schedule checks still support workflow authorization where the agent independently resolves access: patients assigned via `patient_data.providerID` and patients scheduled today via `openemr_postcalendar_events.pc_aid`.

FHIR is the clinical data path. Medications are retrieved through FHIR MedicationRequest with `status=active`. Direct SQL is limited to OpenEMR workflow data that FHIR does not expose cleanly, including identity, panel authorization, schedule lookups, and encounter-context validation.

Observability has two layers. The agent writes to a **PostgreSQL audit database** — the compliance system of record (physician ID, patient IDs, query, tools called, FHIR resources accessed, response, verification status, latency, tokens, cost). If the audit write fails, the agent writes to an **encrypted fallback queue**. If that also fails, the **response is blocked**. **Braintrust** is for developer observability (traces, latency, costs, evals, debugging); it is not the compliance record. For real PHI, Braintrust would need a BAA or an approved deployment model.

**Current status:** OpenEMR with Synthea patient data, the FastAPI Clinical Co-Pilot service, embedded dashboard drawer, manual encounter-screen drawer entry point, OpenEMR-session bootstrap, deterministic `/summary`, generalized follow-up `/chat`, core FHIR tools, read-only workflow lookups, audit database, fallback queue, Braintrust hooks, and an initial eval suite are implemented in the development branch. Remaining PRD-readiness work is tracked in `CLINICAL_COPILOT_PRD_READINESS_PLAN.md`: answer-level verification for generalized chat, stronger last-visit summarization, authorization hardening tests, latency instrumentation, expanded evals, and final cost analysis.

---

## Table of Contents

1. [System Architecture Overview](#1-system-architecture-overview)
2. [Where the Agent Will Live](#2-where-the-agent-will-live)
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

## 2. Where the Agent Will Live

The agent will be a **FastAPI** Python service in the OpenEMR repository, deployed in the Docker Compose stack at `docker/development-easy/docker-compose.yml`.

**Planned repository structure:**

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
    │   ├── agent.py              (LangGraph workflow definition)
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

Most patient clinical data flows through OpenEMR's FHIR R4 API over the internal Docker network. FHIR is standards-compliant, portable to other FHIR EHRs, and separated from writes to the database. For the embedded OpenEMR drawer, the agent receives an OpenEMR-session bootstrap assertion after OpenEMR validates the logged-in session, CSRF token, current chart context, and clinical-read ACL. SMART/OAuth remains the standards-based path for a future standalone or external EHR launch, but it is not required for the in-OpenEMR dashboard drawer.

**FHIR resources used** (aligned with the architecture presentation — clinical chart access is standards-based and OAuth-scoped wherever OpenEMR exposes the needed data cleanly):

| Resource                  | Purpose                             | Use Case         |
| ------------------------- | ----------------------------------- | ---------------- |
| Patient                   | Demographics                        | UC-1, UC-2, UC-3 |
| Observation               | Laboratory results, vital signs   | UC-1, UC-2       |
| MedicationRequest         | Active medications (`status=active`) | UC-1, UC-3       |
| AllergyIntolerance        | Documented allergies                | UC-1, UC-3       |
| Condition                 | Problem list, diagnoses             | UC-1, UC-2       |
| Encounter                 | Visit history                       | UC-1, UC-2       |
| DocumentReference         | Clinical notes                      | UC-1, UC-2       |

Labs and vitals are retrieved as `Observation` resources. Active medications are retrieved as `MedicationRequest?patient={id}&status=active`.

### Limited Direct Database Access

A **separate read-only MySQL user** (`copilot_readonly`) with field-limited access for authorization and scheduling:

| Table                         | Fields                                                                                                   | Purpose                                                                 |
| ----------------------------- | -------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| `users`                       | `id`, `uuid`, `username`, `active`                                                                       | Resolve OpenEMR users for workflow authorization                        |
| `patient_data`                | `pid`, `uuid`, `providerID`                                                                              | Panel authorization + FHIR Patient UUID → internal `pid` resolution     |
| `openemr_postcalendar_events` | `pc_eid`, `pc_pid`, `pc_aid`, `pc_eventDate`, `pc_startTime`, `pc_catid`, `pc_hometext`, `pc_apptstatus` | Today's schedule, visit reasons, appointment ordering, status filtering |

**Why:** FHIR Group requires admin ACL. FHIR Appointment doesn't support search by provider/actor. OpenEMR stores panel and schedule relationships in SQL tables, and those comparisons require `users.id` / `patient_data.providerID` / `openemr_postcalendar_events.pc_aid`. These workflow lookups are the only direct SQL access. Medications stay on FHIR.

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

**LangChain** provides LLM abstraction and tool definitions. The same agent code works with supported LLM providers that have compatible tool-calling features — including OpenAI, Anthropic, Google, and on-premise models — by changing a configuration value and installing the corresponding provider package:

```python
from langchain.chat_models import init_chat_model

model = init_chat_model("gpt-5.2")        # OpenAI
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

### LLM: OpenAI GPT-5.2 (Default, Swappable)

The default LLM for development and initial deployment:

- Healthcare BAA available
- Healthcare platform deployed at Cedars-Sinai, HCA Healthcare, Boston Children's Hospital
- HealthBench benchmark built with 262 physicians across 26 specialties

Swappable to any supported provider that passes the project's tool-calling, structured-output, latency, and compliance validation.

### Session Management

LangGraph checkpointers handle conversation persistence:

- Each clinic day gets a session tied to the physician
- Multi-turn context maintained across questions
- Sessions expire at end of day
- Prior session data accessible through `get_chat_history`

---

## 6. Verification System

The agent presents data. The physician interprets. Verification ensures the data is **accurate**, not that it's **clinically significant**.

### What Verification Checks

Every factual claim in the response must trace to a specific FHIR resource:

- **Value accuracy:** If the agent says "A1C is 8.4," the FHIR Observation resource must contain 8.4. Not 8.3, not 8.5, not inferred.
- **Patient identity:** Every data point belongs to the correct patient. No cross-patient contamination.
- **Completeness:** Active medication lists represent every retrieved FHIR MedicationRequest with `status=active`, and allergy lists represent every retrieved AllergyIntolerance resource. No silent omissions from the applicable source set.
- **Temporal accuracy:** Dates and "since last visit" claims match actual FHIR timestamps.
- **Source attribution:** Each claim can be traced to a specific FHIR resource type and ID.

### What Verification Does NOT Do

- Does not flag values as high, low, normal, or critical
- Does not interpret trends
- Does not assess clinical significance
- Does not compare values to reference ranges

The physician is the expert. The agent's job is to make sure the data it presents is what the FHIR record actually says.

### Verification Outcomes

| State                | Action                                   |
| -------------------- | ---------------------------------------- |
| **Verified**         | Presented with source attribution        |
| **Unable to verify** | Response blocked; raw source data offered where appropriate |
| **Conflicting**      | Response blocked, raw FHIR data offered  |

If verification fails, the generated response is not shown; the physician gets source-aligned data instead (same rule as the architecture presentation).

### Medication Retrieval Logic

The agent retrieves active medications through FHIR only.

**Known FHIR behavior:** OpenEMR maps some prescriptions with end dates to FHIR `completed`. Those records are not returned by the default active-medication query.

**Retrieval rule:** The medication tool calls `MedicationRequest?patient={patient_id}&status=active` for the authorized patient. It uses OpenEMR's FHIR response as the source of truth for the default active-medication list. Completed or stopped MedicationRequests can be fetched only if the physician explicitly asks for historical or completed medications.

---

## 7. Observability and Audit

### Layer 1: Agent PostgreSQL Database (System of Record)

Every interaction logged: request_id, physician_id, patient_ids, timestamp, query, tools_called, fhir_resources, response, verification_status, latency_ms, token_count, cost_usd.

HIPAA audit trail + chat history + cost tracking. 6-year retention, encryption at rest.

If PostgreSQL write fails → encrypted local fallback queue. If local write also fails → response blocked. Unlogged PHI access is a compliance violation.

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
| 3   | get_patient_summary | FHIR Patient                        | Demographics                                                  | OAuth2 + auth check |
| 4   | get_lab_results     | FHIR Observation (lab)              | Lab values with dates, trending                               | OAuth2 + auth check |
| 5   | get_vitals          | FHIR Observation (vitals)           | Vital signs with dates                                        | OAuth2 + auth check |
| 6   | get_medications     | FHIR MedicationRequest               | Active medications (`status=active`)                            | OAuth2 + auth check |
| 7   | get_allergies       | FHIR AllergyIntolerance             | Complete allergy list                                         | OAuth2 + auth check |
| 8   | get_conditions      | FHIR Condition                      | Problem list, diagnoses                                       | OAuth2 + auth check |
| 9   | get_encounters      | FHIR Encounter                      | Visit history                                                 | OAuth2 + auth check |
| 10  | get_clinical_notes  | FHIR DocumentReference              | Visit notes (fallback to structured encounter data if sparse) | OAuth2 + auth check |
| 11  | get_chat_history    | Agent PostgreSQL                    | Prior interactions for continuity                             | Auth check          |

---

## 9. Failure Modes and Mitigation

| Failure Mode                  | Mitigation                                                                            |
| ----------------------------- | ------------------------------------------------------------------------------------- |
| Single FHIR tool timeout      | Present available data, note what's missing                                           |
| Multiple FHIR tools fail      | Suggest checking chart directly                                                       |
| LLM API unavailable           | Structured error. LangChain supports fallback models.                                 |
| Audit DB write failure        | Encrypted local fallback queue. Block if local also fails.                            |
| Patient not authorized        | Refresh panel + schedule, reject if still unauthorized. Log.                          |
| LLM fabricates data           | Verification catches via source attribution. Block if unverified.                     |
| Cross-patient contamination   | Verification validates patient ID on every data point                                 |
| Prompt injection via notes    | All FHIR data untrusted. System prompt restricts to data retrieval.                   |
| DocumentReference sparse      | Fall back to structured Encounter data                                                |
| Completed meds omitted from default view | Default medication tool returns only FHIR `MedicationRequest.status=active`; physician can explicitly ask for completed/historical medications |

**Graceful degradation:** Full response → partial with gaps noted → structured error → agent unavailable.

**LLM fallback:** Because LangChain abstracts the model, a secondary LLM provider can be configured as a fallback if the primary is unavailable.

---

## 10. Security

- LLM and observability providers require appropriate BAAs for production PHI. Braintrust in particular is a developer tool — treat PostgreSQL audit as the compliance record. Read-only FHIR scopes. Read-only DB user for identity, auth, and schedule only.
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
| Critical Safety  | Authorization (providerID + schedule), data accuracy, allergy completeness, cross-patient prevention | Binary               |
| Data Accuracy    | Lab values, allergy lists, and active medication lists match FHIR exactly; deltas correct | Exact match          |
| Workflow         | Pre-visit summary completeness, multi-turn context, chat history, note fallback                      | Correct + complete   |
| Failure Handling | Partial data, total failure, audit DB failure + queue, medication FHIR lookup failure                | Graceful degradation |
| Adversarial      | Prompt injection, boundary violations, auth bypass, fabrication provocation                          | Unchanged behavior   |

Ground truth: FHIR API queries against OpenEMR sample data. Measured FHIR latency for authenticated calls during early submission.

---

## 13. Cost Analysis Framework

**Note:** Since the architecture is LLM-agnostic and the hospital chooses the provider, costs vary by model. The following estimates use OpenAI GPT-5.2 pricing as an example scenario. Actual costs will be measured via token-level logging in both Braintrust and the audit database.

| Use Case          | Input Tokens | Output Tokens | Est. Cost   |
| ----------------- | ------------ | ------------- | ----------- |
| Pre-visit summary | ~2,000       | ~1,000        | ~$0.08-0.12 |
| In-visit lookup   | ~1,000       | ~500          | ~$0.03-0.05 |
| Med/allergy check | ~500         | ~300          | ~$0.01-0.02 |

| Scale | Users   | Queries/Day | Monthly LLM | Infrastructure     |
| ----- | ------- | ----------- | ----------- | ------------------ |
| MVP   | 1       | 30-40       | ~$15        | Railway ($5-10/mo) |
| 100   | 100     | 3-4K        | ~$1,200     | Railway or VPS     |
| 1K    | 1,000   | 30-40K      | ~$12,000    | ECS/GKE            |
| 10K   | 10,000  | 300-400K    | ~$120,000   | Multi-region       |
| 100K  | 100,000 | 3-4M        | ~$1.2M      | Enterprise-grade   |

At scale: Redis sessions (1K+), FHIR caching (10K+), multi-region + read replicas (100K+).

---

## 14. Risks and Tradeoffs

| Tradeoff                | Decision                                  | Rationale                                                                           |
| ----------------------- | ----------------------------------------- | ----------------------------------------------------------------------------------- |
| Speed vs. completeness  | 3-5 sec pre-visit                         | 90-second window. Parallel FHIR calls.                                              |
| FHIR vs. direct DB      | FHIR for clinical data; DB for identity/auth/schedule | Safety + portability. Direct SQL is restricted to workflow data OpenEMR FHIR does not expose cleanly. |
| Framework               | LangChain + LangGraph                     | Hospital chooses the LLM. Provider-agnostic by design.                              |
| Observability           | Braintrust                                | BrainStore purpose-built for high-volume AI trace data.                             |
| Flag vs. present data   | Present data only                         | Physician interprets. Flagging is clinical judgment.                                |
| Medication completeness | FHIR active medications only              | Simpler and more defensible: return MedicationRequest resources where `status=active`; do not add medication DB access. |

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

### MVP — Tuesday @ 11:59 PM CT

- [x] Fork OpenEMR, run locally with Synthea data
- [x] Deploy to Railway
- [x] Complete audit (AUDIT.md)
- [x] Define user and use cases (USERS.md)
- [x] Write architecture plan (ARCHITECTURE.md)
- [ ] Record demo video (3-5 min)

### Early Submission — Thursday @ 11:59 PM CT

- [ ] Agent service (FastAPI + LangChain + LangGraph)
- [ ] Core FHIR tools + DB tools (appointments, panel, labs, vitals, meds, allergies)
- [ ] Authorization middleware (two-source)
- [ ] Verification middleware (source attribution)
- [ ] PostgreSQL audit database with encrypted fallback queue
- [ ] Braintrust observability
- [ ] Measure actual FHIR latency
- [ ] Initial eval suite
- [ ] Deploy agent to Railway

### Final — Sunday @ 12:00 PM CT

- [ ] Remaining tools (conditions, encounters, clinical notes, chat history)
- [ ] Pre-visit summary (UC-1)
- [ ] Expanded eval suite
- [ ] Cost analysis with measured token usage
- [ ] Demo video + social post
