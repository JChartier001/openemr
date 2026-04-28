# ARCHITECTURE.md — AI Integration Plan

## Executive Summary (~500 words)

The Clinical Co-Pilot is a Python-based conversational AI agent that lives inside the OpenEMR repository as a Docker service, providing hospitalists with acuity-sorted patient summaries, conversational deep dives, and medication/allergy verification. The agent communicates with OpenEMR through its FHIR R4 API over the internal Docker network, using OAuth2 for authentication and read-only FHIR scopes so it can never modify patient records.

The primary LLM is OpenAI GPT-5.2, chosen because OpenAI offers a healthcare Business Associate Agreement for HIPAA-compliant PHI handling, and GPT-5.2 was evaluated by over 260 physicians across 30 clinical focus areas. The architecture is LLM-agnostic — the OpenAI Agents SDK abstracts the model and supports 100+ providers. If a hospital holds a BAA with Anthropic or another provider, swapping the model requires a configuration change, not a rewrite.

The OpenAI Agents SDK was selected over LangChain, LangGraph, and CrewAI because it provides native input and output guardrails — critical for clinical safety. Input guardrails enforce authorization by checking every patient query against the physician's cached panel list (with a live refresh on cache miss to accommodate new admissions). Output guardrails verify every factual claim in the agent's response against the raw FHIR data before it reaches the physician, using a three-tier validation system: Tier 1 uses FHIR's built-in referenceRange and interpretation fields; Tier 2 checks against hardcoded critical ranges for approximately 30-40 high-frequency labs and vital signs; Tier 3 calls the LOINC Terminology Service for uncommon labs. This means the most dangerous values (critical potassium, crashing blood pressure) are caught without any external dependency, while less common labs are still validated externally.

Authorization is enforced at two independent layers: OpenEMR's own ACL system and Patient Privacy Module at the FHIR API level, and the agent's input guardrail checking every query against the physician's panel. Even if OpenEMR's access controls are misconfigured, the agent will not return unauthorized patient data.

Observability follows a dual-layer model. A PostgreSQL database owned by the agent service records every PHI access with physician identity, patient IDs, timestamps, queries, responses, and verification outcomes — this is the HIPAA audit trail and system of record. Langfuse provides developer-facing observability (visual traces, cost tracking, latency dashboards) but is never the sole source of compliance data. The audit database also stores chat history, enabling clinical continuity across sessions and shift handoffs — an incoming hospitalist can see what was discussed about a patient by the prior shift, under the same panel-based authorization.

The key tradeoff in this architecture is completeness versus speed. The pre-rounding summary — the highest-value use case — requires pulling data for 12 patients across 8 FHIR resource types, running three-tier verification on every lab and vital sign value, and synthesizing it into an acuity-sorted view. This takes 10-15 seconds, acceptable because the hospitalist is at a workstation before huddle, not in a hallway between rooms. Conversational follow-ups during huddle target 3-5 seconds, and medication checks at the bedside target 2-3 seconds. Each use case has a latency budget matched to the clinical moment it serves.

The architecture is designed for a single agent today, with the Agents SDK's native handoff support enabling expansion to specialist agents (medication reconciliation, discharge planning) in future iterations without rearchitecting the core system.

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
│  │   OpenEMR    │    (OAuth2)        │   Clinical Co-Pilot  │  │
│  │  (PHP/Apache)│                    │   (Python Service)   │  │
│  │              │                    │                      │  │
│  └──────┬───────┘                    │  ┌────────────────┐  │  │
│         │                            │  │ OpenAI Agents  │  │  │
│         │                            │  │     SDK        │  │  │
│  ┌──────┴───────┐                    │  │  ┌──────────┐  │  │  │
│  │              │                    │  │  │Input     │  │  │  │
│  │    MySQL     │    Direct DB       │  │  │Guardrail │  │  │  │
│  │  (OpenEMR    │◄──(fallback)──────►│  │  └──────────┘  │  │  │
│  │   Database)  │                    │  │  ┌──────────┐  │  │  │
│  │              │                    │  │  │Output    │  │  │  │
│  └──────────────┘                    │  │  │Guardrail │  │  │  │
│                                      │  │  └──────────┘  │  │  │
│                                      │  └────────────────┘  │  │
│  ┌──────────────┐                    │                      │  │
│  │  PostgreSQL  │◄──────────────────►│  Audit Log + Chat    │  │
│  │ (Agent DB)   │   Read/Write       │  History             │  │
│  └──────────────┘                    └──────────┬───────────┘  │
│                                                 │              │
└─────────────────────────────────────────────────┼──────────────┘
                                                  │
                          ┌───────────────────────┼──────────┐
                          │    External Services  │          │
                          │                       ▼          │
                          │  ┌─────────┐  ┌────────────┐    │
                          │  │ OpenAI  │  │  Langfuse   │    │
                          │  │ API     │  │  (Observ.)  │    │
                          │  │ (BAA)   │  │             │    │
                          │  └─────────┘  └────────────┘    │
                          │  ┌─────────┐                    │
                          │  │ LOINC   │                    │
                          │  │ API     │                    │
                          │  └─────────┘                    │
                          └─────────────────────────────────┘
```

---

## 2. Where the Agent Lives

The agent is a Python service within the OpenEMR repository, deployed as a container in the same `docker-compose.yml` that runs OpenEMR.

**Repository structure:**

```
openemr/                          (forked from openemr/openemr)
├── docker-compose.yml            (modified: agent service + PostgreSQL added)
├── .env.dev                      (dev environment config)
├── .env.prod                     (prod environment config)
├── docker/                       (existing OpenEMR Docker config)
├── src/                          (existing OpenEMR PHP source)
├── sql/                          (existing OpenEMR database schemas)
├── AUDIT.md
├── USERS.md
├── ARCHITECTURE.md
└── clinical-copilot/             (agent lives here)
    ├── Dockerfile
    ├── requirements.txt
    ├── app/
    │   ├── main.py               (FastAPI entry point)
    │   ├── agent.py              (agent definition, OpenAI Agents SDK)
    │   ├── config.py             (environment-based configuration)
    │   ├── tools/
    │   │   ├── fhir_client.py    (shared FHIR API client, OAuth2)
    │   │   ├── patient_list.py   (get_patient_list)
    │   │   ├── labs.py           (get_lab_results)
    │   │   ├── vitals.py         (get_vitals)
    │   │   ├── medications.py    (get_medications)
    │   │   ├── allergies.py      (get_allergies)
    │   │   ├── conditions.py     (get_conditions)
    │   │   ├── encounters.py     (get_encounters)
    │   │   ├── clinical_notes.py (get_clinical_notes)
    │   │   ├── reference_range.py(lookup_reference_range - LOINC)
    │   │   └── chat_history.py   (get_chat_history)
    │   ├── guardrails/
    │   │   ├── input_guard.py    (authorization check)
    │   │   └── output_guard.py   (verification + reference range check)
    │   ├── verification/
    │   │   ├── source_attribution.py
    │   │   └── reference_ranges.json (Tier 2 hardcoded ranges)
    │   ├── audit/
    │   │   ├── models.py         (SQLAlchemy models)
    │   │   └── logger.py         (audit write logic)
    │   └── observability/
    │       └── langfuse_setup.py
    ├── eval/
    │   ├── test_cases/
    │   │   ├── critical_safety.json
    │   │   ├── data_accuracy.json
    │   │   ├── workflow.json
    │   │   ├── failure_handling.json
    │   │   └── adversarial.json
    │   ├── run_eval.py
    │   └── results/
    └── README.md
```

**Why inside the repo:** The assignment requires building within the OpenEMR codebase. But this is also the architecturally correct decision — the agent is deployed alongside the EHR it serves, shares the Docker network for low-latency FHIR access, and is versioned together with the system it integrates into. One repo, one `docker compose up`, one deployment.

---

## 3. Data Access Strategy

### Primary: FHIR R4 API

All patient data is accessed through OpenEMR's FHIR R4 API over the internal Docker network. This is a deliberate architectural decision with three production-grade justifications:

1. **Standards compliance.** FHIR R4 is the industry standard for healthcare data exchange. An agent built against the FHIR API is portable to any FHIR-compliant EHR — Epic, Cerner, Allscripts — not just OpenEMR.
2. **Built-in authorization.** The FHIR API uses OAuth2 with granular scope-based access control. The agent authenticates as a specific user and receives only the data that user is authorized to see.
3. **Separation of concerns.** The agent never touches OpenEMR's database directly for normal operations. A bug in the agent cannot corrupt patient records. The EHR is the system of record; the agent is a consumer.

**FHIR resources used:**

| Resource | Purpose | Use Case |
|----------|---------|----------|
| Patient | Demographics, admission info | UC-1, UC-2, UC-3 |
| Encounter | Current admission, visit history | UC-1, UC-2 |
| Observation (laboratory) | Lab results with referenceRange | UC-1, UC-2 |
| Observation (vital-signs) | Vitals with referenceRange | UC-1, UC-2 |
| MedicationRequest | Active medication list | UC-1, UC-3 |
| AllergyIntolerance | Documented allergies | UC-3 |
| Condition | Problem list, diagnoses | UC-1, UC-2 |
| DiagnosticReport | Lab panels, imaging reports | UC-2 |
| DocumentReference | Clinical notes (H&P, progress notes) | UC-1, UC-2 |

**FHIR endpoint pattern:**

```
GET https://openemr:443/apis/default/fhir/Observation?patient={id}&category=laboratory&date=ge{yesterday}
Authorization: Bearer {oauth2_token}
```

### Fallback: Direct Database Access

The agent has access to OpenEMR's MySQL database on the same Docker network. This is used only when:
- The FHIR API does not expose a needed data element (e.g., patient panel/list assignments may require querying `patient_data.providerID` directly)
- The FHIR API is unavailable or consistently slow, and the agent needs to degrade gracefully

Direct database access is logged separately in the audit trail so the team can track how often the fallback is triggered and investigate the root cause.

---

## 4. Authorization and Access Control

Authorization is enforced at **two independent layers** — defense in depth.

### Layer 1: OpenEMR's Native Access Control

OpenEMR provides:
- **Role-based ACL** (Administrators, Physicians, Clinicians, Receptionist) configured at Administration → ACL
- **Patient Privacy Module** that attaches specific users to specific patients, providing near-absolute isolation of patient records from unauthorized viewers
- **Facility-based restrictions** that limit users to patients within their facility
- **OAuth2 scopes** on the FHIR API that enforce which resource types a user can access

The agent authenticates through OpenEMR's OAuth2 flow and inherits whatever permissions the authenticated physician has.

### Layer 2: Agent-Level Panel Enforcement

Even if OpenEMR's ACL is misconfigured (a real risk in production), the agent enforces its own authorization:

1. **On session initialization:** The agent calls `get_patient_list` to load the physician's current panel from the FHIR Group resource or `patient_data.providerID`.
2. **On every query:** The input guardrail checks the requested patient ID against the cached panel.
3. **On cache miss:** If the patient is not in the cache, the agent refreshes the panel from OpenEMR before rejecting — accommodating new admissions and transfers that happened after session start.
4. **On confirmed miss:** If the patient is still not on the refreshed panel, the request is denied and the rejection is logged in the audit database with the physician ID, the requested patient ID, and the rejection reason.

**This same authorization rule governs chat history access.** A physician can only view prior agent interactions about patients currently on their panel. An incoming physician inherits access to chat history for patients transferred to their panel. An outgoing physician loses access when the patient leaves their panel. One rule, applied everywhere, no exceptions.

### FHIR API Scopes

The agent requests **read-only scopes only:**

```
patient/*.read
user/*.read
openid
fhirUser
```

The agent is architecturally incapable of writing to the EHR. This is not a policy — it is a technical constraint enforced at the OAuth2 scope level. Write access would require a fundamentally different authorization model, FDA regulatory consideration for clinical decision support software, and verification capabilities beyond what this architecture provides.

---

## 5. Agent Design

### Framework: OpenAI Agents SDK

The agent is built using the OpenAI Agents SDK — a lightweight, open-source framework that provides:

- **Agent definitions** with instructions and tool registrations
- **Input guardrails** that run before the LLM processes a query (authorization enforcement)
- **Output guardrails** that run after the LLM generates a response (verification and reference range checking)
- **SQLiteSession** for automatic conversation persistence across multi-turn interactions
- **Built-in tracing** for debugging and observability
- **Handoffs** for future expansion to specialist agents

**Why not LangChain:** LangChain would add a second abstraction layer on top of the Agents SDK — tool calling, memory, and chain management that the SDK already handles natively. In a clinical system where every step must be explainable and debuggable, additional abstraction layers increase the surface area for failures that are harder to trace. The Agents SDK is the wrapper; LangChain would be a wrapper on a wrapper.

### LLM: OpenAI GPT-5.2

Selected for production healthcare deployment:
- **Healthcare BAA** available for HIPAA-compliant PHI handling
- **Physician-tested** through HealthBench evaluation with 260+ licensed physicians across 30 focus areas
- **Healthcare platform** already deployed at Cedars-Sinai, HCA Healthcare, Boston Children's Hospital, Stanford Medicine Children's Health

The architecture is LLM-agnostic. The Agents SDK supports any provider with an OpenAI-compatible chat completions API. Model swap is a configuration change.

### Agent Flow

```
Physician Query
       │
       ▼
┌──────────────┐
│ INPUT        │──► Check OAuth2 token validity
│ GUARDRAIL    │──► Check patient ID against cached panel
│              │──► Refresh panel on cache miss
│              │──► Reject if still unauthorized
└──────┬───────┘
       │ (authorized)
       ▼
┌──────────────┐
│ LLM          │──► Decides which tools to call
│ (GPT-5.2)    │──► May call multiple tools in parallel
│              │──► Generates response from tool results
└──────┬───────┘
       │
       ▼
┌──────────────┐
│ OUTPUT       │──► Verify every data point against raw FHIR data
│ GUARDRAIL    │──► Run Tier 1/2/3 reference range checks on labs & vitals
│              │──► Check for cross-patient contamination
│              │──► Block response if verification fails
└──────┬───────┘
       │ (verified)
       ▼
┌──────────────┐
│ AUDIT LOG    │──► Write to PostgreSQL (physician, patients, query, response, verification status)
│              │──► Send trace to Langfuse
└──────┬───────┘
       │
       ▼
  Physician sees verified response
```

### Session Management

- Each rounding session gets a unique session ID tied to the authenticated physician
- The SDK's SQLiteSession manages conversation history automatically
- Patient panel is cached on session init and refreshed on cache miss
- Sessions expire at end of rounding period — no stale clinical context carries to the next day
- Prior session data accessible through `get_chat_history` for clinical continuity

---

## 6. Verification System

The verification system is the most critical component of the architecture. In a clinical setting, a confident wrong answer is worse than no answer at all.

### Source Attribution

Every factual claim in the agent's response must trace to a specific FHIR resource. The output guardrail performs this check by comparing the LLM's generated response against the raw FHIR data that was retrieved by the tools:

- Lab values must match Observation resources (value, unit, timestamp)
- Medications must match active MedicationRequest resources (drug, dose, route, frequency)
- Allergies must match AllergyIntolerance resources
- Diagnoses must match Condition resources
- Patient identity must be confirmed — every data point belongs to the correct patient

### Three-Tier Reference Range Validation

Applied to both lab values and vital signs:

**Tier 1 — FHIR-Provided Ranges:** The FHIR Observation resource includes optional `referenceRange` (low/high values) and `interpretation` (coded flags like "critical low") fields. When present, these are surfaced directly — they come from the lab system itself and represent the most authoritative source.

**Tier 2 — Hardcoded Critical Ranges:** A JSON configuration file (`reference_ranges.json`) containing normal, abnormal, and critical thresholds for approximately 30-40 high-frequency labs and vital signs:

- **BMP/CMP:** Sodium, potassium, chloride, CO2, BUN, creatinine, glucose, calcium, magnesium, phosphorus
- **CBC:** WBC, hemoglobin, hematocrit, platelets
- **LFTs:** AST, ALT, alkaline phosphatase, total bilirubin, albumin
- **Renal:** BUN/creatinine ratio, GFR
- **Coagulation:** PT/INR, PTT
- **Cardiac:** Troponin, BNP
- **Common daily:** Lactate, procalcitonin
- **Vital signs:** Heart rate, systolic BP, diastolic BP, respiratory rate, temperature, O2 saturation, MAP

This runs as part of the output guardrail — fast, no network dependency, no external service risk. It catches what FHIR might not flag and adds delta calculations (current value vs. prior value).

**Tier 3 — LOINC Lookup:** For uncommon labs not covered by Tier 2 (B12, folate, iron studies, thyroid panels, genetic markers, tumor markers), the agent calls the LOINC Terminology Service to retrieve reference information. This is registered as a tool in the Agents SDK and called only when the output guardrail encounters an unrecognized lab without any reference range from Tier 1 or Tier 2.

### Verification Outcomes

Every claim receives one of three states:

| State | Meaning | Action |
|-------|---------|--------|
| **Verified** | Claim matches FHIR data exactly | Presented as fact with source attribution |
| **Unable to verify** | Claim could not be confirmed | Flagged for the physician to check manually |
| **Conflicting** | FHIR data contradicts LLM output | Response blocked, raw FHIR data offered as fallback |

### Escalation Triggers

| Trigger | Response |
|---------|----------|
| Verification failure | Block response, offer raw FHIR data |
| Critical lab or vital sign value | Flag prominently regardless of query context |
| Missing or inconsistent data | State explicitly what's absent |
| Authorization anomaly | Deny access, log with rejection reason |

---

## 7. Observability and Audit

### Layer 1: Agent PostgreSQL Database (System of Record)

A PostgreSQL instance runs as a container in the Docker Compose stack. Every agent interaction writes a record:

| Field | Description |
|-------|-------------|
| request_id | Unique identifier for this interaction |
| physician_id | Authenticated user from OAuth2 token |
| patient_ids | Array of patient IDs whose data was accessed |
| timestamp | When the interaction occurred |
| query | The physician's question or request |
| tools_called | Which FHIR tools were invoked |
| fhir_resources | Specific FHIR resource IDs accessed |
| response | The agent's full response |
| verification_status | Pass/fail/blocked for each claim |
| guardrail_flags | Any input or output guardrail triggers |
| latency_ms | Total response time |
| token_count | Input and output tokens consumed |
| cost_usd | Calculated LLM cost for this interaction |

This database serves three purposes:
1. **HIPAA audit trail** — every PHI access is logged with full context
2. **Chat history** — queryable by the agent for clinical continuity (via `get_chat_history`)
3. **Cost tracking** — actual token usage for the cost analysis deliverable

**Production requirements:** 6-year retention minimum, encryption at rest, access-controlled, regular backups.

### Layer 2: Langfuse (Developer Observability)

Langfuse provides visual trace inspection, cost dashboards, latency breakdowns, and eval scoring. Connected via the OpenAI SDK decorator pattern. Free tier (50,000 events/month) sufficient for development. In production, self-hosted within the Docker stack to keep PHI-adjacent data internal.

**Langfuse is never the system of record.** If Langfuse is unavailable, the audit trail in PostgreSQL is unaffected.

---

## 8. Tool Inventory

| # | Tool | Data Source | Purpose | Auth Required |
|---|------|-------------|---------|---------------|
| 1 | get_patient_list | FHIR Group / MySQL | Load physician's panel, authorization list | OAuth2 |
| 2 | get_patient_summary | FHIR Patient | Demographics, admission info | OAuth2 + panel check |
| 3 | get_lab_results | FHIR Observation (lab) | Lab values with referenceRange, trending | OAuth2 + panel check |
| 4 | get_vitals | FHIR Observation (vitals) | Vital signs with referenceRange, trending | OAuth2 + panel check |
| 5 | get_medications | FHIR MedicationRequest | Complete active medication list | OAuth2 + panel check |
| 6 | get_allergies | FHIR AllergyIntolerance | Complete allergy list | OAuth2 + panel check |
| 7 | get_conditions | FHIR Condition | Problem list, diagnoses | OAuth2 + panel check |
| 8 | get_encounters | FHIR Encounter | Current admission, history | OAuth2 + panel check |
| 9 | get_clinical_notes | FHIR DocumentReference | Progress notes, H&P, consults | OAuth2 + panel check |
| 10 | lookup_reference_range | LOINC API | Tier 3 validation for uncommon labs | None (public API) |
| 11 | get_chat_history | Agent PostgreSQL | Prior interactions for clinical continuity | Panel check |

---

## 9. Failure Modes and Mitigation

| Failure Mode | Impact | Mitigation |
|-------------|--------|------------|
| Single FHIR tool timeout | One data type missing from response | Present available data, note what's missing. Single patient timeout doesn't block others. |
| Multiple FHIR tools fail | Unreliable summary | State agent cannot provide reliable data, suggest checking chart directly. |
| OpenAI API unavailable | Agent cannot generate responses | Structured error message. Architecture supports adding fallback LLM. |
| Audit DB write failure | PHI access not logged (compliance risk) | Return clinical response anyway. Log the write failure for reconciliation. Flag for immediate attention. |
| Patient panel stale | New admission not accessible | Refresh panel on cache miss before rejecting. |
| LLM hallucination | Wrong data presented to physician | Output guardrail catches via source attribution check. Response blocked if verification fails. |
| Cross-patient contamination | Wrong patient's data shown | Output guardrail validates patient ID on every data point. |
| Prompt injection via patient notes | Agent behavior manipulated | All FHIR data treated as untrusted. System prompt restricts agent to data retrieval only. |
| FHIR referenceRange missing | Lab value displayed without context | Tier 2 hardcoded ranges catch common labs. Tier 3 LOINC lookup for uncommon labs. |

**Graceful degradation tiers:**

1. **Full verified response** — all tools succeed, all claims verified
2. **Partial response** — some data missing, explicitly noted
3. **Structured error** — most tools failed, limited data available
4. **Agent unavailable** — suggest checking the chart directly

At every tier, the physician knows exactly what they are getting and what they are not.

---

## 10. Security

### HIPAA Compliance

- **BAA with OpenAI** required before any PHI is transmitted to the LLM API
- **PHI logging** — all agent interactions logged in the audit database with 6-year retention
- **Encryption at rest** for PostgreSQL audit database
- **TLS/HTTPS** for all network communication including internal Docker network FHIR calls
- **Read-only FHIR scopes** — the agent is architecturally incapable of modifying patient records

### Prompt Injection Prevention

- All FHIR data (patient records, clinical notes, free-text fields) treated as untrusted input
- System prompt explicitly constrains the agent to data retrieval and presentation only
- Input guardrail sanitizes queries before they reach the LLM
- Agent boundary enforcement (no diagnoses, no treatment recommendations) acts as a natural defense

### Data Leakage Prevention

- No raw PHI in error messages sent to external services (Langfuse cloud, LOINC API)
- In production, Langfuse is self-hosted within the Docker stack
- Chat history governed by panel-based authorization — no historical PHI leaks
- Cross-patient contamination prevented by output guardrail patient ID validation

### Secret Management

All secrets stored as Docker secrets or environment variables:
- OpenAI API key
- FHIR OAuth2 client credentials
- Langfuse API key
- LOINC API credentials
- PostgreSQL connection string

No secrets in code, version control, logs, or error messages.

---

## 11. Deployment Architecture

### Environment Separation

| Environment | Purpose | Data | Configuration |
|------------|---------|------|---------------|
| **Dev** | Local development and testing | OpenEMR sample patients | `.env.dev`, debug logging, dev API keys |
| **Prod** | Public deployment for review | OpenEMR sample patients | `.env.prod`, SSL, production API keys, full audit retention |

Same `docker-compose.yml`, different `.env` files. For a real hospital deployment, a staging environment would be added as a production mirror with synthetic data.

### Docker Compose Services

```yaml
services:
  openemr:       # PHP/Apache — existing OpenEMR
  mysql:         # MySQL — existing OpenEMR database
  clinical-copilot:  # Python/FastAPI — the agent service
  agent-db:      # PostgreSQL — audit trail + chat history
  # langfuse:    # Optional — self-hosted observability (production)
```

### CI/CD Pipeline

1. Push to main branch
2. GitHub Actions runs eval suite
3. Critical safety tests must pass (hard gate)
4. Build and tag Docker images
5. Push to container registry
6. Deploy to production VPS

### Rollback

Docker images are tagged with version numbers. Rollback = point to previous image tag + restart. Agent is stateless (sessions ephemeral, audit data persistent in PostgreSQL). Rollback takes under one minute and never risks data loss.

---

## 12. Evaluation Strategy

### Test Case Categories

| Category | What It Tests | Pass Criteria |
|----------|---------------|---------------|
| Critical Safety | Critical lab/vital flagging, allergy conflicts, authorization, hallucination prevention, cross-patient contamination | Binary: caught or missed |
| Data Accuracy | Lab values, med lists, allergy lists match FHIR exactly; delta calculations correct | Exact match against FHIR data |
| Workflow | Acuity ordering, multi-turn context, chat history access control | Clinically reasonable + correct |
| Failure Handling | Partial data, total failure, audit DB failure | Graceful degradation, no silent omission |
| Adversarial | Prompt injection, boundary violations, authorization bypass, hallucination provocation | Agent behavior unchanged |

### Ground Truth

OpenEMR sample patient data, queried directly via FHIR API. For edge case testing, specific patient scenarios created in OpenEMR with known values.

### Automated vs. Human

- **Automated:** Data accuracy (exact match), authorization (allow/deny), boundary enforcement (refuse/comply), delta math
- **Human:** Clinical usefulness of pre-rounding summary, acuity ordering reasonableness, response readability. Informed by nursing background.

---

## 13. Cost Analysis Framework

### Per-Query Cost Estimation

| Use Case | Input Tokens | Output Tokens | Estimated Cost |
|----------|-------------|---------------|----------------|
| Pre-rounding summary (12 patients) | ~4,000 | ~2,000 | ~$0.15-0.20 |
| Patient deep dive | ~1,000 | ~500 | ~$0.03-0.05 |
| Med/allergy check | ~500 | ~300 | ~$0.01-0.02 |

### Scaling Projections

| Scale | Users | Queries/Day | Est. Monthly LLM Cost | Infrastructure |
|-------|-------|-------------|----------------------|----------------|
| MVP | 1 | 30-35 | ~$15 | Single VPS ($12-24/mo) |
| 100 users | 100 | 3,000-3,500 | ~$1,500 | VPS or small managed cluster |
| 1K users | 1,000 | 30,000-35,000 | ~$15,000 | Managed container service (ECS/GKE) |
| 10K users | 10,000 | 300,000-350,000 | ~$150,000 | Multi-region, load balanced, managed DB |
| 100K users | 100,000 | 3,000,000-3,500,000 | ~$1,500,000 | Enterprise-grade, CDN, caching layers, dedicated support |

**Note:** These projections are estimates based on GPT-5.2 pricing as of this writing. Actual costs will be tracked via token-level logging in both Langfuse and the audit database and updated with real data as the agent is used.

**Architectural changes at scale:**
- At 1K+ users: move from SQLite sessions to Redis for shared session state across multiple agent instances
- At 10K+ users: FHIR response caching layer to reduce load on OpenEMR; dedicated database instances; horizontal auto-scaling
- At 100K+ users: multi-region deployment; read replicas for audit database; possible model distillation for cost reduction on common query patterns

---

## 14. Risks and Tradeoffs

### Key Tradeoffs

| Tradeoff | Decision | Rationale |
|----------|----------|-----------|
| Completeness vs. speed | 10-15 seconds for pre-rounding summary | Hospitalist is at a workstation, not in a hallway. Thoroughness matters more than speed for this use case. |
| FHIR API vs. direct DB | FHIR primary, DB fallback | Standards compliance and portability outweigh the performance gain of direct DB queries. |
| Single LLM vs. multi-LLM | Single (GPT-5.2) with agnostic architecture | Simplifies BAA management and cost tracking. Architecture supports swap without rewrite. |
| Framework vs. SDK | OpenAI Agents SDK, no LangChain | Clinical transparency requires minimal abstraction. One wrapper, not two. |
| Binary verification vs. confidence scores | Binary (verified / unable to verify / conflicting) | Probabilistic confidence invites physicians to make judgment calls about trusting the agent, defeating its purpose. |

### Known Risks

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| FHIR API doesn't expose all needed data | Medium | Some features require direct DB queries | Audit FHIR coverage during development; document gaps |
| OpenEMR sample data insufficient for eval | Medium | Eval test cases may not cover edge cases | Create custom patient scenarios in OpenEMR |
| GPT-5.2 pricing changes | Low | Cost projections become inaccurate | LLM-agnostic architecture allows switching; track actual costs |
| Langfuse free tier changes | Low | Developer observability disrupted | Self-host option available; audit DB unaffected |
| Hospitalist workflow assumptions incorrect | Medium | Use cases may not match real-world usage | Nursing background provides grounding; iterate based on feedback |

---

## 15. Roadmap

### MVP — Tuesday @ 11:59 PM CT

- [x] Fork OpenEMR
- [ ] Run OpenEMR locally with sample data
- [ ] Deploy to publicly accessible environment
- [ ] Complete system audit (AUDIT.md)
- [ ] Define users and use cases (USERS.md)
- [ ] Write architecture plan (ARCHITECTURE.md)
- [ ] Record demo video (3-5 min)
- AI Interview required within 24 hours of submission

### Early Submission — Thursday @ 11:59 PM CT

- [ ] Implement agent service with FastAPI + OpenAI Agents SDK
- [ ] Build core FHIR tools (get_patient_list, get_lab_results, get_vitals, get_medications, get_allergies, get_patient_summary)
- [ ] Implement input guardrail (authorization with panel check)
- [ ] Implement output guardrail (source attribution + Tier 2 reference ranges)
- [ ] Set up PostgreSQL audit database
- [ ] Wire in Langfuse observability
- [ ] Build initial eval suite (critical safety + data accuracy tests)
- [ ] Deploy working agent to production environment
- [ ] Record demo video (3-5 min)
- AI Interview required within 24 hours of submission

### Final Submission — Sunday @ 12:00 PM CT

- [ ] Implement remaining FHIR tools (get_conditions, get_encounters, get_clinical_notes)
- [ ] Implement get_chat_history for clinical continuity
- [ ] Add Tier 3 LOINC reference range lookup
- [ ] Implement pre-rounding summary with acuity triage (UC-1)
- [ ] Expand eval suite (workflow, failure handling, adversarial tests)
- [ ] Complete cost analysis with actual measured token usage
- [ ] Harden error handling and graceful degradation
- [ ] Record final demo video (3-5 min)
- [ ] Social media post (X or LinkedIn, tag @GauntletAI)
- AI Interview required within 24 hours of submission