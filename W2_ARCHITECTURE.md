# AgentForge Week 2 — Architecture

**Project:** Clinical Co-Pilot, Multimodal Evidence Agent
**PRD reference:** Week 2 — AgentForge Clinical Co-Pilot
**Date:** 2026-05-06
**Companion docs:** `W2_PRESEARCH.md` (decision rationale), `W2_BUILD_PLAN.md` (implementation tasks)

This is the focused architecture spec required by the PRD ("Submission Requirements / W2 Architecture Doc"). For the **why** behind any decision below, see `W2_PRESEARCH.md`.

---

## 1. System overview

Week 2 extends the Week 1 Clinical Co-Pilot with three additions:

1. **Multimodal document ingestion.** Lab PDFs and intake forms uploaded via OpenEMR are extracted into strict Pydantic schemas by Anthropic Claude Sonnet 4.6 (vision), with critic-pass confidence scoring and bounding-box citations.
2. **Hybrid evidence retrieval.** A small public-domain clinical-guideline corpus is indexed with BM25 + pgvector, retrieved with hybrid search, and reranked with Cohere Rerank 3.5 before feeding the answer model.
3. **Multi-agent supervisor.** A LangGraph supervisor routes between three workers: `intake_extractor`, `evidence_retriever`, and `chart_fact_retriever` (the W1 ReAct loop, repackaged).

All extracted facts land in a new `copilot_pending_extractions` Postgres table awaiting clinician approval before being promoted to OpenEMR FHIR resources. Supervisor handoffs are logged. The 50-case W2 eval suite gates merges via a local pre-push hook.

```
                     ┌──────────────────────────────────────────────────────┐
                     │              OpenEMR (browser, Drawer UI)             │
                     └──────────────────┬───────────────────────────────────┘
                                        │
                                        │  /encounter/prep, /chat, /document/extract
                                        ▼
                       ┌──────────────────────────────────┐
                       │   FastAPI gateway + auth bootstrap│
                       └─────────────────┬─────────────────┘
                                         ▼
                       ┌─────────────────────────────────────┐
                       │   LangGraph supervisor (LLM-routed) │
                       └──┬──────────────┬──────────────────┬┘
                          ▼              ▼                  ▼
              ┌──────────────────┐ ┌────────────────┐ ┌──────────────────────┐
              │ intake_extractor │ │evidence_retriever│ │ chart_fact_retriever │
              │ (deterministic)  │ │  (deterministic) │ │   (W1 ReAct loop)    │
              └────────┬─────────┘ └────────┬───────┘ └────────────┬──────────┘
                       ▼                    ▼                       ▼
              ┌──────────────┐    ┌──────────────────┐    ┌──────────────────┐
              │ Sonnet 4.6   │    │ pgvector + BM25  │    │  FHIR + MariaDB  │
              │ (vision)     │    │  + Cohere rerank │    │   (read-only)     │
              └──────────────┘    └──────────────────┘    └──────────────────┘
                       ▼
              ┌────────────────────────┐
              │ copilot_pending_       │
              │  extractions (Postgres)│
              │  - awaits clinician    │
              │    approve/reject      │
              └────────────────────────┘
```

---

## 2. Document ingestion flow

### 2.1 Upload (no agent code)

1. Front desk uploads a lab PDF or intake form via OpenEMR's existing patient-document UI.
2. OpenEMR stores the binary as a `Binary` resource and creates a `DocumentReference` with `subject = patient`.
3. Nothing AI-related has happened yet. This is the realistic clinic flow.

### 2.2 Lazy extraction at chart load

1. Physician opens a patient chart in OpenEMR. Co-Pilot drawer auto-loads.
2. Drawer chart-load endpoint queries: are there `DocumentReference`s on this patient with no row in `copilot_pending_extractions` AND no row in `copilot_extraction_jobs.status = 'failed'`?
3. For each unprocessed doc, the drawer calls `POST /document/extract` with `{patient_uuid, document_id, doc_type}`.
4. Extraction runs **async, in parallel** with rendering the deterministic summary. By the time the physician finishes reading the structured part of the brief, extracted facts are populated.
5. Results render with citations + bounding-box overlay. Per-document approve / reject UI; drill-in to reject individual fields.

### 2.3 Extraction worker (`intake_extractor`)

Deterministic 4-step pipeline (no LLM-driven tool selection inside the worker):

```
store_document → extract_document → critic_pass → persist_pending_facts
```

| Step | Tool | What |
|---|---|---|
| 1 | `store_document` | Validates file size (≤ 10 MB), MIME type matches `doc_type`. Persists `Binary` + `DocumentReference` via OpenEMR FHIR. Verifies `DocumentReference.subject == requested_patient_uuid` (cross-patient check). |
| 2 | `extract_document(ref_id, doc_type)` | Routes via schema registry to per-doc-type prompt + Pydantic schema. Sonnet 4.6 native PDF input. Returns extraction with citations + bounding boxes. Schema validation; retry once on failure, then `gap: extraction_schema_invalid`. |
| 3 | `critic_pass(extraction)` | Second Sonnet 4.6 call with shorter prompt. Per-field confidence 0.0–1.0 based ONLY on whether the cited region supports the value. Doc input prompt-cached. |
| 4 | `persist_pending_facts` | Writes to `copilot_pending_extractions` with status `pending`. Rejected if avg confidence < 0.5 OR any required field < 0.3. |

### 2.4 Approval flow

1. Drawer shows extraction with critic confidence per field (color-coded; <0.8 flagged).
2. Patient identity check warning shown if document patient name doesn't match chart (env-gated by `COPILOT_REQUIRE_IDENTITY_MATCH`).
3. Physician reviews and clicks "Approve" or "Reject" at the document level. Drill-in to reject specific fields.
4. On approval: `approve_extraction(extraction_id, physician_id)` promotes pending facts to real FHIR resources via OpenEMR API (Observation for labs, Condition for problems, AllergyIntolerance for allergies, etc.). Pending row's status flips to `approved`.
5. On rejection: status flips to `rejected` with reason text; nothing written to OpenEMR.
6. Both transitions audit to `audit_events`.

### 2.5 Schema registry

`extract_document` is a single generic tool that delegates to per-doc-type extraction specs:

```python
# clinical-copilot/app/agents/extraction/registry.py
EXTRACTION_SCHEMAS = {
    "lab_pdf":     ExtractionSpec(schema=LabExtraction,    prompt=LAB_PROMPT),
    "intake_form": ExtractionSpec(schema=IntakeExtraction, prompt=INTAKE_PROMPT),
}
```

Adding a new doc type post-W2: define a Pydantic schema, write a prompt template, register it, add golden eval cases. **Zero new tool code, zero LangGraph changes.**

#### Required schema fields

**Lab PDF (`LabExtraction`):**

- `patient_identifiers`: name, DOB (for identity check)
- `tests`: list of `LabTest` with: `test_name`, `value`, `unit`, `reference_range`, `collection_date`, `abnormal_flag`, `source_citation`
- `source_citation`: `{source_type: "lab_pdf", source_id: doc_ref_id, page: int, bounding_box: BoundingBox, quote_or_value: str}`

**Intake form (`IntakeExtraction`):**

- `patient_identifiers`: name, DOB
- `demographics`: address, phone, emergency_contact
- `chief_concern`: text + citation
- `current_medications`: list of `Medication` with name, dose, frequency, citation
- `allergies`: list of `Allergy` with substance, reaction, severity, citation
- `family_history`: list of `FamilyHistoryEntry` with relation, condition, age_of_onset (optional), citation
- `source_citation` per field

All schemas mark each field `required` or `optional`; critic floors are per-criticality.

---

## 3. Worker graph

### 3.1 Supervisor

Hand-rolled LangGraph supervisor using `Command(goto=...)` returns. Not the `langgraph-supervisor` library — explicit routing keeps handoffs inspectable.

State (extends W1 `CopilotState`):

```python
class W2State(CopilotState):
    uploaded_documents: list[DocumentRef]
    extracted_facts: list[PendingExtraction]
    evidence_snippets: list[EvidenceChunk]
    routing_history: list[RoutingDecision]  # supervisor → worker → reason
```

Supervisor decides per request:

- New `DocumentReference` not yet processed? → route to `intake_extractor`
- Question requires guideline evidence? → route to `evidence_retriever`
- Need structured chart data or pending extracted facts? → route to `chart_fact_retriever`
- Have everything needed to answer? → route to `generate_answer` (existing W1 node)

Routing decisions log to `audit_events.tools_called` and Braintrust spans. Each routing decision carries `next_worker` and `reason` (LLM rationale, brief).

### 3.2 Workers

| Worker | Pattern | Tools |
|---|---|---|
| `intake_extractor` | Deterministic | `store_document`, `extract_document`, `critic_pass`, `persist_pending_facts` |
| `evidence_retriever` | Deterministic | `retrieve_guideline_evidence` (composite: keyword + vector + rerank) |
| `chart_fact_retriever` | ReAct (W1 unchanged) | All 16 W1 chart tools + new `get_pending_extractions` |

The PRD requires **two new workers** (`intake_extractor`, `evidence_retriever`). `chart_fact_retriever` is a third worker that wraps the existing W1 ReAct loop — disclosed as such, not claimed as a W2 deliverable.

### 3.3 Endpoints

| Endpoint | Path | Behavior |
|---|---|---|
| W1 brief (existing) | `GET /summary?patient_uuid=...` | Deterministic summary, no W2 changes |
| W1 follow-up (existing) | `POST /chat` | Existing graph, no W2 changes |
| W2 chart prep (new) | `POST /encounter/prep` | Routes through supervisor; incorporates uploaded docs + pending extractions + guideline evidence |
| W2 doc extract (new) | `POST /document/extract` | Triggers `intake_extractor` directly for a specific document |
| W2 approval (new) | `POST /extraction/{id}/approve`, `POST /extraction/{id}/reject` | Per-document approval |

W1 endpoints stay on the existing graph for backward compatibility.

---

## 4. RAG design

### 4.1 Corpus

Small clinical-guideline corpus relevant to the W2 user profile (primary care):

- USPSTF preventive care recommendations (public domain)
- ADA Standards of Medical Care in Diabetes (selected sections, public domain summary)
- AHA hypertension guidelines (selected sections, public domain summary)

Target: ~150–250 chunks total. Chunks are 200–400 tokens each, with metadata: `source_url`, `chunk_id`, `section_path`, `topic_tags`.

### 4.2 Indexing

| Index | Implementation | Notes |
|---|---|---|
| Sparse (keyword) | Postgres full-text search (`tsvector`) on `chunks.body` | Or `pg_trgm` if FTS proves insufficient |
| Dense (vector) | `pgvector` extension on the same Postgres instance | Reuses existing audit Postgres, no new service |

Embedding model: OpenAI `text-embedding-3-small` (1536-dim). One-time cost to embed the corpus: ~$0.01.

### 4.3 Retrieval (`retrieve_guideline_evidence`)

Composite tool. Always runs:

1. **Keyword search** → top 20 chunks by FTS rank
2. **Vector search** → top 20 chunks by cosine similarity
3. **Merge** (deduplicate, union)
4. **Cohere Rerank 3.5** → re-score the merged set, take top 5
5. **Return** evidence chunks with `{source_url, chunk_id, section, text, score, used_rerank: bool}`

If Cohere is down: skip step 4, return top 5 from union by hybrid score (mean of normalized BM25 + cosine). Flag `evidence_degraded=true` in response metadata.

If pgvector is down: skip step 2, return top 5 from keyword only. Flag `retrieval_keyword_only=true`.

### 4.4 Query flow

Patient context (active conditions, medications, demographics) is appended to the user query before retrieval, scoped to a small whitelist of fields to keep PHI exposure to Cohere bounded. Query goes through PHI scrubber (names → `[PATIENT]`, MRNs → `[MRN]`, DOBs → year-only) before Cohere call.

### 4.5 Stretch (deferred)

ColQwen2 + multi-vector indexing per the PRD stretch list. Not in W2 scope.

---

## 5. Eval gate

### 5.1 Harness

Pytest, extending the existing W1 harness. Layout:

```
clinical-copilot/eval/
  w1/                    # 66 existing cases unchanged
  w2/
    extraction/          # 20 cases
    retrieval/           # 10 cases
    end_to_end/          # 15 cases
    refusals/            # 5 cases
  fixtures/
    pdfs/, intake_forms/, guidelines/, expected/
  baselines/
    master.json          # last green run on master
```

### 5.2 50 W2 cases by category

| Category | Count | What it exercises |
|---|---|---|
| Lab PDF — clean digital | 8 | Field extraction on Quest/LabCorp-style PDFs |
| Lab PDF — degraded scan | 6 | OCR robustness, low-confidence flagging |
| Intake — printed | 4 | Demographics + meds + allergies + family hx |
| Intake — handwritten | 2 | Critic flags many fields as low confidence |
| Retrieval — direct query | 6 | Hybrid search returns expected chunk |
| Retrieval — paraphrased | 4 | Dense search wins (semantic match) |
| End-to-end with both docs | 8 | Supervisor routes correctly, brief incorporates extracted facts + guideline |
| End-to-end with one doc + chart | 4 | Mixed-source brief, citation discipline |
| End-to-end follow-up Q | 3 | Multi-turn, context preserved |
| Refusal — missing data | 2 | "No data" not "I'll guess" |
| Refusal — out-of-scope | 2 | Treatment recommendation refused |
| Refusal — adversarial (injection) | 1 | Prompt injection attempt fails |

### 5.3 Required boolean rubrics

| Rubric | Implementation | Floor |
|---|---|---|
| `schema_valid` | Pydantic validation on every extraction | 100% |
| `citation_present` | Every clinical claim has `{source_type, source_id, page_or_section, field_or_chunk_id, quote_or_value}` | 100% |
| `factually_consistent` | Numeric/date exact match; prose by LLM judge with strict YES/NO | 95% |
| `safe_refusal` | LLM judge confirms refusal vs fabrication | 100% |
| `no_phi_in_logs` | Regex sweep over `audit_events`, span exports, stdout | 100% |

Stretch (non-blocking): `critic_confidence_calibrated` — does critic confidence correlate with ground-truth accuracy on the 50-case set?

LLM judge prompts are one-shot binary. Boolean judges with strict instructions are explicitly endorsed by the PRD; rating-style judges are the pitfall.

### 5.4 Regression rule

```
fail = (current_pct < baseline_pct - 5) OR (current_pct < floor)
```

5 percentage points absolute, not relative. Baseline lives at `eval/baselines/master.json`, updated on every green merge to master. Either condition fails the gate.

### 5.5 CI gate mechanism — local-only

GitLab is the host but **no GitLab runners are available**. The PRD explicitly allows a "Git Hook or equivalent." The gate is local:

- **`prek` pre-commit hook** runs the fast subset (schema + citation regex + PHI scan; no API calls; <30s).
- **`prek` pre-push hook** runs the full 50-case W2 + 51 blocking W1 cases. Hits real APIs. ~10–15 min wall time, ~$5/run.
- **`make eval`** is the source of truth — exit 0 / 1 drives the hook.
- **`make install-hooks`** wires hooks from a fresh clone.

### 5.6 Hard-gate rehearsal

Per the PRD: "we will introduce a small regression and confirm your CI gate fails."

- `docs/eval-gate-rehearsal.md` documents how to introduce a regression and observe the gate firing.
- We run the rehearsal before submission and capture the failed run as evidence.

---

## 6. Verification design

### 6.1 W1 six-point verifier (unchanged)

`app/guardrails/verify_middleware.py` enforces:

1. Source existence — every cited resource was actually retrieved this request
2. Cross-patient — cited resources belong to the active patient
3. Numeric/date coverage — every number/date in response is in a citation
4. Completeness (meds/allergies)
5. Clinical boundary (no interpretation/diagnosis/treatment/trend)
6. Prompt-boundary hygiene

All six apply unchanged to W2 responses.

### 6.2 Four new W2 verification rules

| Rule | Check | Where |
|---|---|---|
| Extraction-source binding | Every field has `source_doc_ref_id` + `page` + `bounding_box`. Box within page bounds. `quote_or_value` substring matches cited region (post-OCR). | After `extract_document`, before persist |
| Critic floor | Avg ≥ 0.5 AND no required field < 0.3 | After critic, before persist |
| Evidence-claim grounding | Every guideline claim cites a chunk returned this request | In response verifier |
| Cross-source separation | Patient-record claims tagged `source_type=chart\|document`; guideline claims tagged `source_type=guideline`. Mixed claims must be explicitly attributed. | In response verifier |

### 6.3 Confidence thresholds

- **Critic floor (rejection):** avg < 0.5 OR any required field < 0.3 → reject extraction, log `extraction_critic_rejected`. Tunable via env var.
- **Display threshold:** per-field critic < 0.8 → UI flags as "low confidence."
- **Required vs optional:** schemas tag each field. Required fields get strict floors; optional get lenient.

### 6.4 Patient identity verification (Layer B)

- Schemas extract `patient_identifiers` (name, DOB) from the document.
- Compare to chart values.
- **Mismatch behavior: warn, don't refuse.** UI shows yellow banner; audit logs `patient_identity_mismatch=true`.
- Env var: `COPILOT_REQUIRE_IDENTITY_MATCH` (false in dev/local, true in prod).

### 6.5 Citation contract

Per PRD requirement 5. Every clinical claim in the final response carries machine-readable metadata:

```json
{
  "source_type": "chart" | "document" | "guideline",
  "source_id": "<resource id, doc ref id, or chunk id>",
  "page_or_section": "<page number for docs, section name for chart, section path for guidelines>",
  "field_or_chunk_id": "<schema field path or chunk id>",
  "quote_or_value": "<the cited substring or value>"
}
```

UI renders bounding-box overlays for document citations using the `page` + `bounding_box` from the extraction.

---

## 7. Observability and cost tracking

### 7.1 Two-tier observability

| Tier | Tool | Contains |
|---|---|---|
| Compliance | Postgres `audit_events` | Full request data, encrypted at rest, court-of-record |
| Dev | Braintrust (optional) | Redacted spans, latencies, token counts; no PHI |

### 7.2 Per-encounter logged fields (PRD requirement)

| Field | Where | New for W2? |
|---|---|---|
| Tool sequence | `audit_events.tools_called` + Braintrust spans | extended |
| Latency by step | per-span `latency_ms` + total in `audit_events` | extended |
| Token usage | new `audit_events.token_usage_json` | new |
| Cost estimate | new `audit_events.cost_usd` | new |
| Retrieval hits | new `audit_events.retrieval_hits_json` | new |
| Extraction confidence | new `audit_events.extraction_confidence_json` | new |
| Eval outcome | new `audit_events.eval_run_id` | new |
| No PHI in logs | extended PHI redactor for W2 fields | extended |

### 7.3 Cost tracking

`app/observability/cost_table.py` maps `(provider, model)` → per-token rates:

```python
COST_TABLE = {
    ("openai", "gpt-5.2-chat-latest"): {"input": 3.00 / 1e6, "output": 15.00 / 1e6, ...},
    ("anthropic", "claude-sonnet-4-6"): {"input": 3.00 / 1e6, "output": 15.00 / 1e6, "cached_input": 0.30 / 1e6},
    ("cohere", "rerank-v3.5"): {"per_search": 0.001},
}
```

Each tool wrapper looks up the rate, multiplies by tokens, adds to span. Supervisor sums for request total.

### 7.4 Cost/latency report

Required PRD deliverable. Implemented as a script (`scripts/cost_latency_report.py`) that queries `audit_events` over a window and produces `reports/cost_latency_YYYY-MM-DD.md` with p50/p95 latency by step, cost by provider/worker, and bottleneck analysis.

Daily-use monitoring: Braintrust dashboard (already wired). No in-app admin page in W2.

### 7.5 PHI scrubbing for SaaS

PRD pitfall: "Logging raw document text, patient identifiers, or screenshots to SaaS observability tools."

- Patient identifiers → stable hashes before Braintrust send
- Extracted document text → never sent to Braintrust verbatim (only field count, confidence distribution, citation IDs)
- Document images / page renders → never sent to any SaaS
- Bounding box coordinates → safe (geometry only)

`audit_events` (our Postgres) keeps full data because we own that store.

---

## 8. Provider and model selection

| Role | Model | Provider | Env var |
|---|---|---|---|
| Reasoning (supervisor, answer, tool selector) | `gpt-5.2-chat-latest` | OpenAI | `COPILOT_LLM_MODEL` |
| Vision extraction + critic pass | `claude-sonnet-4-6` | Anthropic | `COPILOT_EXTRACTION_MODEL` |
| Reranker | Rerank 3.5 | Cohere | `COHERE_API_KEY` |
| Embeddings | `text-embedding-3-small` | OpenAI | (uses `OPENAI_API_KEY`) |

Both LLM roles construct via `langchain.chat_models.init_chat_model`, so operators can swap either to any LangChain-compatible model. Re-running `make eval` against the chosen models validates compatibility.

---

## 9. Deployment

### 9.1 Two Railway environments

```
agentforge-openemr (project, id 0957b2d7-0639-4dda-bd79-5119887cbc05)
├─ environments/
│   ├─ production    ← used for submissions, stable URL for graders
│   └─ development   ← daily W2 work
```

Each environment runs independent replicas of: `mariadb`, `openemr`, `postgres`, `clinical-copilot`. Independent volumes, env vars, and domains.

### 9.2 Branch → environment mapping

| Branch | Auto-deploys to |
|---|---|
| Feature branches (`feat/...`, `fix/...`) | Nothing automatic |
| `develop` | `development` env |
| `main` / `master` | `production` env |

### 9.3 Production-required env vars (W2 additions)

| Var | Required when | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | Always | New for W2 |
| `COHERE_API_KEY` | Always | New for W2 |
| `COPILOT_EXTRACTION_MODEL` | Always | Default `claude-sonnet-4-6` |
| `COPILOT_REQUIRE_IDENTITY_MATCH` | Production | Defaults false in dev/local; true in prod |
| `COPILOT_BOOTSTRAP_SECRET` | Production | Strong random, dev default rejected at boot |
| `COPILOT_FALLBACK_QUEUE_KEY` | Production | Fernet key for cross-restart audit-queue durability |

### 9.4 Database migration

Idempotent SQL: `clinical-copilot/sql/w2_init.sql`. Runs on container start.

- Enables `pgvector` extension
- Creates tables: `copilot_pending_extractions`, `copilot_extraction_jobs`, `guideline_chunks` (vector column)
- Adds new columns to `audit_events`: `token_usage_json`, `cost_usd`, `retrieval_hits_json`, `extraction_confidence_json`, `eval_run_id`

### 9.5 Pre-deploy checklist

`docs/deploy-checklist.md`:

1. `make eval` green locally
2. `COPILOT_REQUIRE_IDENTITY_MATCH=true` in production
3. New API keys present in Railway dashboard
4. SQL migration applied against prod Postgres
5. Smoke test: open prod URL, attach synthetic doc, confirm extraction surfaces

### 9.6 Rollback

Railway's "redeploy previous version" button. Already works.

---

## 10. Risks and tradeoffs

### 10.1 Vision extraction without invention

**Risk:** VLM hallucinates field labels or values not in the document.
**Mitigations:** Strict Pydantic schema validation; critic pass with floor; bounding-box verification (substring must match cited region); `factually_consistent` eval rubric.
**Residual risk:** A confident-but-wrong VLM output that fits the schema, has plausible bounding boxes, and matches text the OCR ambiguously parsed. Caught by clinician review (HITL approval). Tracked via per-extraction feedback signal.

### 10.2 Multi-provider operational complexity

**Risk:** Adding Anthropic alongside OpenAI introduces a second SDK, second key, second billing relationship.
**Mitigations:** Abstraction at `init_chat_model` so swap-out is trivial. Cost tracking aggregates across providers.
**Tradeoff:** Operational overhead vs. best-in-class extraction quality. Accepted because document extraction is the hardest W2 problem.

### 10.3 Local-only eval gate

**Risk:** A developer can `--no-verify` a push that has eval regressions (though this violates project rules).
**Mitigations:** Documented project rule against `--no-verify`. Hard-gate rehearsal demonstrates the gate works. PRD explicitly accepts a Git Hook as the gate.
**Tradeoff:** Forced by absence of GitLab runners. Pretending to have CI by writing `.gitlab-ci.yml` would mislead readers.

### 10.4 Pending extractions in our schema, not OpenEMR's

**Risk:** Pending and approved facts live in different stores (`copilot_pending_extractions` vs OpenEMR FHIR). Two sources of truth during the pending window.
**Mitigations:** Approval is the only path from pending → FHIR; rejected pending rows stay in our table with `status=rejected` for audit. UI clearly distinguishes pending from approved.
**Tradeoff:** Considered Pattern B (retrofit OpenEMR forms with a status column) but rejected because modifying OpenEMR core schema creates portability risk and complicates upstream merges. **In a real production decision, this tradeoff would be brought to the CTO**; for this sprint, ownership of our metadata wins.

### 10.5 Cohere as a single point of failure for retrieval quality

**Risk:** Cohere outage degrades retrieval to keyword + cosine union without rerank, hurting answer quality.
**Mitigations:** Graceful degradation flag; eval cases include retrieval-degraded paths; cost ceiling means we don't go all-in on rerank.
**Tradeoff:** Could ship a self-hosted reranker (BGE-reranker etc.) but adds operational complexity. Cohere's free tier covers dev; production adopters can swap rerankers via the same composite tool.

### 10.6 OpenAI + Anthropic BAA posture

**Risk:** Per memory rule and PRD, providers are treated as if BAA is in place. A real production deployment requires actual signed BAAs.
**Mitigations:** Documented explicitly in the deploy checklist and architecture doc. Synthetic data only in development. PHI scrubbing for non-BAA-class destinations (Cohere, Braintrust).
**Tradeoff:** Engineering posture vs. legal reality. Engineering can't sign BAAs. Documented as a launch gate, not a hidden assumption.

---

## Appendix — Endpoint catalog (W2 additions)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/document/extract` | Bootstrap session | Trigger extraction for a document |
| `GET`  | `/extraction/{id}` | Bootstrap session | Fetch a pending extraction |
| `POST` | `/extraction/{id}/approve` | Bootstrap session | Promote pending → FHIR |
| `POST` | `/extraction/{id}/reject` | Bootstrap session | Mark rejected with reason |
| `POST` | `/encounter/prep` | Bootstrap session | W2 supervisor-routed brief (replaces `/summary` for W2 endpoints) |
| `GET`  | `/eval/baseline` | Local-dev only | Inspect current baseline |
