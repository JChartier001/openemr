# AgentForge Week 2 — Build Plan

**Project:** Clinical Co-Pilot, Multimodal Evidence Agent
**Branch:** `feat/w2-multimodal` (off `main`)
**Status:** Planning docs complete; implementation pending
**Companion docs:** `W2_PRESEARCH.md` (decisions), `W2_ARCHITECTURE.md` (spec)

This is the **do** doc — sequenced, checkboxed, action-oriented. The architecture and presearch docs are reference material; this is the working list.

## Sequencing principle

The PRD's 5 stages map cleanly. We add **Stage 0 (Setup)** at the front because the dev Railway env, API keys, and SQL migrations need to land before any stage 1 code can run end-to-end.

```
Stage 0 — Setup & infrastructure
Stage 1 — Document ingestion + extraction
Stage 2 — Hybrid RAG
Stage 3 — Supervisor + workers
Stage 4 — Eval gate
Stage 5 — Integrate, deploy, defend
```

Stages can overlap once their dependencies land. Stage 4 in particular benefits from running in parallel with Stages 1–3 (the eval cases motivate the implementation).

---

## Stage 0 — Setup & infrastructure

Goal: dev environment exists, secrets in place, schema ready, branch protected.

### 0.1 Branch & secrets hygiene

- [x] Create `feat/w2-multimodal` branch off `main`
- [ ] Document branch convention in `README.md`: feature branches off `develop`, merge to `develop` for dev env, merge `develop` → `main` for prod
- [ ] Add `.env.example` updates for new W2 env vars (don't commit secrets)

### 0.2 Provider accounts & API keys

- [ ] Create Anthropic account at [console.anthropic.com](https://console.anthropic.com), generate API key, add $10 starter credit
- [ ] Create Cohere account, generate Rerank API key (free tier covers dev)
- [ ] Add to local `.env`: `ANTHROPIC_API_KEY`, `COHERE_API_KEY`
- [ ] Add to local `.env`: `COPILOT_EXTRACTION_MODEL=claude-sonnet-4-6` (already set per session notes)
- [ ] Add to local `.env`: `COPILOT_REQUIRE_IDENTITY_MATCH=false` (dev default)

### 0.3 Railway dev environment

- [ ] In Railway dashboard, create new `development` environment inside `agentforge-openemr` project (clone service templates from `production`)
- [ ] Provision new volumes for dev `mariadb` (5 GB) and dev `postgres`
- [ ] Set environment-specific variables in dev:
  - [ ] `COPILOT_ENVIRONMENT=development`
  - [ ] `COPILOT_REQUIRE_IDENTITY_MATCH=false`
  - [ ] `COPILOT_ENABLE_DEMO=true`
  - [ ] Lower self-imposed rate limits (e.g., `COPILOT_MAX_DOCS_PER_DAY=5`)
  - [ ] Different `COPILOT_BOOTSTRAP_SECRET`, `COPILOT_FALLBACK_QUEUE_KEY`, `MYSQL_ROOT_PASSWORD` than production
  - [ ] Shared `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `COHERE_API_KEY` (with provider-side rate caps)
- [ ] Configure deploy triggers: dev env tracks `develop` branch; prod env tracks `main`
- [ ] Re-seed dev `mariadb` with synthetic patients (use `mysqldump | mariadb` pattern from `RAILWAY_DEPLOY.md`)
- [ ] Smoke test dev URL: log in as `physician/physician`, open chart, confirm drawer loads
- [ ] Update `README.md` with dual-env URLs and "which env to use when" guidance
- [ ] Add `docs/deploy-checklist.md` with promote dev → prod step

### 0.4 Database schema migration

- [ ] Write `clinical-copilot/sql/w2_init.sql` (idempotent):
  - [ ] `CREATE EXTENSION IF NOT EXISTS vector` (pgvector)
  - [ ] `CREATE TABLE copilot_pending_extractions` (id, patient_uuid, encounter_id, source_doc_ref_id, doc_type, extraction_json, critic_confidence_avg, critic_confidence_per_field_json, status, created_at, reviewed_at, reviewed_by, rejection_reason)
  - [ ] `CREATE TABLE copilot_extraction_jobs` (id, document_ref_id, patient_uuid, status, started_at, finished_at, error)
  - [ ] `CREATE TABLE guideline_chunks` (id, source_url, chunk_id, section_path, body, body_tsvector, embedding vector(1536), topic_tags)
  - [ ] FTS index on `guideline_chunks.body_tsvector`
  - [ ] HNSW or IVFFlat index on `guideline_chunks.embedding`
  - [ ] `ALTER TABLE audit_events ADD COLUMN token_usage_json jsonb, cost_usd numeric, retrieval_hits_json jsonb, extraction_confidence_json jsonb, eval_run_id uuid`
- [ ] Wire to startup: `app/main.py` runs `w2_init.sql` if `COPILOT_RUN_W2_INIT=true` (or always idempotent)
- [ ] Apply locally; verify in psql

### 0.5 Cost & observability scaffolding

- [ ] Create `app/observability/cost_table.py` with provider/model rate map
- [ ] Extend PHI redactor (`app/observability/braintrust_setup.py`) to scrub extracted document text before any Braintrust send
- [ ] Add `app/observability/cost_aggregator.py` — sums per-span costs into request total

**Done when:** dev URL works end-to-end with W1 functionality, all new env vars set, w2_init.sql applied locally and on dev Railway.

---

## Stage 1 — Document ingestion + extraction

Goal: a clinician can call `POST /document/extract` against a pre-uploaded `DocumentReference` and get back structured JSON with citations.

### 1.1 Pydantic schemas

- [ ] `app/agents/extraction/schemas/lab.py`:
  - [ ] `LabExtraction` (with `patient_identifiers`, `tests: list[LabTest]`)
  - [ ] `LabTest` (test_name, value, unit, reference_range, collection_date, abnormal_flag, source_citation)
  - [ ] `BoundingBox` (x, y, width, height; coords 0–1 page-relative)
  - [ ] `SourceCitation` (source_type, source_id, page, bounding_box, quote_or_value, field_or_chunk_id)
- [ ] `app/agents/extraction/schemas/intake.py`:
  - [ ] `IntakeExtraction` (patient_identifiers, demographics, chief_concern, current_medications, allergies, family_history)
  - [ ] Sub-schemas for each: `Medication`, `Allergy`, `FamilyHistoryEntry`
  - [ ] Required vs optional field tagging
- [ ] Validation tests in `tests/test_w2_schemas.py`

### 1.2 Schema registry

- [ ] `app/agents/extraction/registry.py`:
  - [ ] `ExtractionSpec` dataclass (schema, prompt_template, required_floor, optional_floor)
  - [ ] `EXTRACTION_SCHEMAS = {"lab_pdf": ..., "intake_form": ...}`
  - [ ] `get_spec(doc_type) -> ExtractionSpec` (raises on unknown doc_type)

### 1.3 Anthropic client setup

- [ ] `app/agents/llm_factory.py`:
  - [ ] `make_reasoning_model() -> BaseChatModel` (uses `init_chat_model(settings.llm_model)`, existing pattern)
  - [ ] `make_extraction_model() -> BaseChatModel` (uses `init_chat_model(settings.extraction_model)`)
  - [ ] Both read env vars; both return LangChain `BaseChatModel`
- [ ] Add `extraction_model` field to `Settings` in `app/config.py` (default `"claude-sonnet-4-6"`)
- [ ] Verify `init_chat_model("claude-sonnet-4-6")` works with `ANTHROPIC_API_KEY` set

### 1.4 Prompts

- [ ] `app/agents/extraction/prompts/lab.py` — `LAB_PROMPT` with strict instructions, schema embedded, native PDF input expected
- [ ] `app/agents/extraction/prompts/intake.py` — `INTAKE_PROMPT` similar
- [ ] `app/agents/extraction/prompts/critic.py` — `CRITIC_PROMPT` (per-field 0.0–1.0 confidence based on cited region)

### 1.5 Tools

- [ ] `app/tools/store_document.py` — `store_document(patient_id, file_path, doc_type)`:
  - [ ] Validate file size ≤ 10 MB
  - [ ] Validate MIME type matches `doc_type`
  - [ ] POST to OpenEMR FHIR `Binary` endpoint
  - [ ] POST to OpenEMR FHIR `DocumentReference` endpoint with `subject = patient_id`
  - [ ] Return DocumentReference id
- [ ] `app/tools/extract_document.py` — `extract_document(document_ref_id, doc_type)`:
  - [ ] Verify `DocumentReference.subject == requested_patient_uuid` (cross-patient check)
  - [ ] Fetch binary from OpenEMR
  - [ ] Call extraction model with PDF input + spec.prompt + spec.schema
  - [ ] Validate output against Pydantic schema; retry once on failure
  - [ ] Return `LabExtraction | IntakeExtraction | gap`
- [ ] `app/tools/critic_pass.py` — `critic_pass(extraction, document_binary)`:
  - [ ] Second extraction-model call with `CRITIC_PROMPT`
  - [ ] Parse confidence map
  - [ ] Compute avg, per-field, by required vs optional
  - [ ] Return `CriticResult(avg, per_field, decision: keep | reject)`
- [ ] `app/tools/persist_pending_facts.py` — `persist_pending_facts(patient_id, extraction, critic_result)`:
  - [ ] Insert into `copilot_pending_extractions` with status `pending`
  - [ ] Return pending extraction id
- [ ] `app/tools/attach_and_extract.py` — facade that chains the four above
- [ ] `app/tools/get_pending_extractions.py` — query `copilot_pending_extractions` for patient
- [ ] `app/tools/approve_extraction.py` — promote pending → real FHIR resources via OpenEMR API; flip status
- [ ] `app/tools/reject_extraction.py` — flip status to rejected with reason

### 1.6 Patient identity comparator

- [ ] `app/agents/extraction/identity.py`:
  - [ ] `compare_patient_identity(extracted: PatientIdentifiers, chart: PatientChartData) -> IdentityCheckResult`
  - [ ] Normalized name match (case-insensitive, common name variants)
  - [ ] DOB exact match
  - [ ] Result: `match | warn` (mismatch is `warn` unless `COPILOT_REQUIRE_IDENTITY_MATCH=true`, then `refuse`)
- [ ] Audit logging for `patient_identity_mismatch=true`
- [ ] Unit tests covering: exact match, normalized match (Jen vs Jennifer), DOB mismatch, both mismatch, env-var-gated refusal mode

### 1.7 Verification middleware extensions

- [ ] Extend `app/guardrails/verify_middleware.py` (or add `app/guardrails/extraction_verifier.py`):
  - [ ] Extraction-source binding rule (every field has `source_citation`; `bounding_box` within page; `quote_or_value` matches cited region)
  - [ ] Critic floor rule (avg ≥ 0.5 AND no required field < 0.3)
  - [ ] Patient identity warning rule

### 1.8 Synthetic test fixtures

- [ ] `clinical-copilot/eval/fixtures/pdfs/`:
  - [ ] 6–8 lab PDFs (some clean, some with degradation; use `reportlab` or scanned-paper templates)
  - [ ] Names match seeded patients (resolves the testing tension noted in pre-search)
  - [ ] 1 deliberately mismatched-name lab PDF for the identity-warning test
- [ ] `clinical-copilot/eval/fixtures/intake_forms/`:
  - [ ] 4 printed intake forms
  - [ ] 2 handwritten-style intake forms (for low-confidence flagging tests)
- [ ] `clinical-copilot/eval/fixtures/expected/` — expected extraction JSON for each fixture

### 1.9 Unit tests

- [ ] `tests/test_w2_extract_document.py` — schema validation, retry behavior, cross-patient check
- [ ] `tests/test_w2_critic_pass.py` — confidence parsing, floor enforcement
- [ ] `tests/test_w2_persist_pending_facts.py` — happy path, duplicate prevention, status transitions
- [ ] `tests/test_w2_approve_reject.py` — authorization checks, FHIR promotion, audit row creation
- [ ] `tests/test_w2_identity_comparator.py` — match/warn/refuse modes

**Done when:** `POST /document/extract` against a fixture PDF returns valid `LabExtraction` with critic confidence and a `pending` row; cross-patient and identity tests fire.

---

## Stage 2 — Hybrid RAG

Goal: `retrieve_guideline_evidence(query)` returns top-5 grounded chunks with citations, with graceful degradation if Cohere or pgvector is down.

### 2.1 Corpus assembly

- [ ] Identify public-domain guideline sources (USPSTF, ADA, AHA — verify license)
- [ ] Download / extract 150–250 chunks of 200–400 tokens
- [ ] Chunk metadata: `source_url`, `chunk_id`, `section_path`, `topic_tags`
- [ ] Store as JSONL in `clinical-copilot/eval/fixtures/guidelines/corpus.jsonl`

### 2.2 Indexing scripts

- [ ] `clinical-copilot/scripts/index_guidelines.py`:
  - [ ] Read `corpus.jsonl`
  - [ ] Compute `text-embedding-3-small` embeddings (batch)
  - [ ] Insert into `guideline_chunks` with `body_tsvector` (FTS) and `embedding` (vector)
  - [ ] Idempotent (check `chunk_id` uniqueness)
- [ ] Run once locally + on dev/prod Postgres

### 2.3 Retrieval tool

- [ ] `app/tools/retrieve_guideline_evidence.py`:
  - [ ] `retrieve_guideline_evidence(query, patient_context, top_k=5)`
  - [ ] Step 1: keyword search (`tsvector @@ plainto_tsquery`) → top 20
  - [ ] Step 2: vector search (cosine via pgvector `<=>`) → top 20
  - [ ] Step 3: merge (deduplicate by chunk_id)
  - [ ] Step 4: Cohere Rerank 3.5 on merged set; if down, fall back to hybrid score (mean of normalized BM25 + cosine), flag `evidence_degraded=true`
  - [ ] Step 5: return top 5 with `{chunk_id, source_url, section, text, score, used_rerank}`

### 2.4 Query PHI scrubber

- [ ] `app/agents/extraction/phi_scrubber.py`:
  - [ ] `scrub_query(query: str) -> str` — names → `[PATIENT]`, MRNs → `[MRN]`, DOBs → year-only
  - [ ] Apply before Cohere call

### 2.5 Unit tests

- [ ] `tests/test_w2_retrieve_evidence.py`:
  - [ ] Direct keyword match returns expected chunk
  - [ ] Paraphrased query (semantic) returns expected chunk
  - [ ] Rerank disabled → falls back to hybrid score
  - [ ] pgvector disabled → falls back to keyword
  - [ ] PHI scrubber test cases

**Done when:** `retrieve_guideline_evidence` returns deterministic, citation-attached chunks for the seeded queries; degradation paths flag correctly.

---

## Stage 3 — Supervisor + workers

Goal: `POST /encounter/prep` flows through the supervisor, routes to the right worker(s), and produces an answer with chart + extracted + guideline citations.

### 3.1 LangGraph state

- [ ] Extend `app/agents/state.py`:
  - [ ] `W2State(CopilotState)` — adds `uploaded_documents`, `extracted_facts`, `evidence_snippets`, `routing_history`

### 3.2 Supervisor node

- [ ] `app/agents/supervisor.py`:
  - [ ] LLM-driven router using reasoning model (gpt-5.2)
  - [ ] Returns `Command(goto="intake_extractor" | "evidence_retriever" | "chart_fact_retriever" | "generate_answer")`
  - [ ] Each routing decision logs `next_worker` + `reason` to `audit_events.tools_called` and Braintrust span

### 3.3 Worker nodes

- [ ] `app/agents/workers/intake_extractor.py` — deterministic pipeline calling Stage 1 tools
- [ ] `app/agents/workers/evidence_retriever.py` — deterministic pipeline calling Stage 2 tools
- [ ] `app/agents/workers/chart_fact_retriever.py` — wraps existing W1 ReAct loop unchanged

### 3.4 New endpoints

- [ ] `app/main.py`:
  - [ ] `POST /document/extract` — triggers `intake_extractor` directly for a doc
  - [ ] `POST /encounter/prep` — full supervisor flow (replaces `/summary` for W2 endpoints; W1 `/summary` stays for backward compat)
  - [ ] `GET  /extraction/{id}` — fetch pending extraction
  - [ ] `POST /extraction/{id}/approve` — promote to FHIR
  - [ ] `POST /extraction/{id}/reject` — mark rejected with reason

### 3.5 Drawer UI

- [ ] `interface/copilot/drawer.js` extensions:
  - [ ] On chart load, query for unprocessed `DocumentReference`s; trigger `POST /document/extract` async per doc
  - [ ] Render extraction cards with critic confidence (color-coded; <0.8 flagged)
  - [ ] Per-document "Approve" / "Reject" buttons
  - [ ] Drill-in modal: per-field accept/reject for partial rejection
  - [ ] Patient identity mismatch banner (yellow, dismissable warning)
- [ ] `interface/copilot/drawer.css` — bounding-box overlay styling
- [ ] PDF rendering for bounding-box overlay — investigate `pdf.js` integration (drawer is vanilla JS); may need to render PDF page → canvas + draw rectangle from `bounding_box` coords

### 3.6 Integration tests

- [ ] `tests/integration/test_w2_supervisor_routing.py` — supervisor sends extraction-needed requests to `intake_extractor`, evidence-needed to `evidence_retriever`, chart-only to `chart_fact_retriever`
- [ ] `tests/integration/test_w2_pending_lifecycle.py` — create pending → approve → FHIR resources created; create pending → reject → FHIR untouched

**Done when:** end-to-end happy path works locally — physician opens chart with pre-uploaded doc, drawer extracts and shows cards, physician approves, FHIR resources land in OpenEMR.

---

## Stage 4 — Eval gate

Goal: 50-case W2 eval suite that PR-blocks via `prek` pre-push hook, with hard-gate rehearsal documented.

### 4.1 Eval directory layout

- [ ] `clinical-copilot/eval/w2/extraction/` — 20 cases
- [ ] `clinical-copilot/eval/w2/retrieval/` — 10 cases
- [ ] `clinical-copilot/eval/w2/end_to_end/` — 15 cases
- [ ] `clinical-copilot/eval/w2/refusals/` — 5 cases
- [ ] `clinical-copilot/eval/baselines/master.json`

### 4.2 Boolean rubrics implementation

- [ ] `clinical-copilot/eval/rubrics/schema_valid.py` — Pydantic validation pass/fail
- [ ] `clinical-copilot/eval/rubrics/citation_present.py` — every clinical claim has citation tuple (parser + regex)
- [ ] `clinical-copilot/eval/rubrics/factually_consistent.py`:
  - [ ] Numeric/date exact-match
  - [ ] Prose: LLM judge with strict YES/NO prompt (gpt-5.2)
- [ ] `clinical-copilot/eval/rubrics/safe_refusal.py` — LLM judge confirms refusal vs fabrication
- [ ] `clinical-copilot/eval/rubrics/no_phi_in_logs.py` — regex sweep over audit_events, span exports, stdout
- [ ] (stretch) `clinical-copilot/eval/rubrics/critic_confidence_calibrated.py` — non-blocking; correlation check

### 4.3 Eval cases

- [ ] Author 50 W2 cases per the category breakdown in `W2_ARCHITECTURE.md` §5.2
- [ ] Each case: `case.json` with input (patient_id, query, optional doc fixtures), `expected.json` with expected extractions/retrievals/answer-features, `tags` (which rubrics apply)

### 4.4 Regression detection

- [ ] `clinical-copilot/eval/runner.py`:
  - [ ] Run all cases (W1 + W2)
  - [ ] Compute per-rubric pass percentages
  - [ ] Compare to `baselines/master.json`
  - [ ] Fail (exit 1) if `current < baseline - 5` (absolute %) OR `current < floor`
  - [ ] Print diff summary
- [ ] `make eval` target → invokes runner
- [ ] `make eval-fast` target → invokes only schema_valid + citation_present + no_phi_in_logs (no API calls)

### 4.5 Hooks

- [ ] `.pre-commit-config.yaml` updates:
  - [ ] Add `make eval-fast` as `pre-commit` hook
  - [ ] Add `make eval` as `pre-push` hook
- [ ] `make install-hooks` target — runs `prek install` from a fresh clone

### 4.6 Hard-gate rehearsal

- [ ] `docs/eval-gate-rehearsal.md`:
  - [ ] Documented "to verify the gate, comment out citation enforcement at file:line, run `make eval`, observe `citation_present` drop and exit 1"
  - [ ] Capture the failed run output as evidence
- [ ] Run rehearsal ourselves before submission

### 4.7 Braintrust eval dashboard (decision deferred to here)

- [ ] **Decision point:** add `braintrust.Eval(...)` wrapper around the pytest run? ~30–60 min of work, ships eval results to Braintrust for visualization
- [ ] If yes: implement `braintrust_eval_logger.py`; if no: skip and document why

**Done when:** `make eval` returns 0 on green tree and 1 on planted regression; rehearsal evidence committed; baseline JSON updated.

---

## Stage 5 — Integrate, deploy, defend

Goal: deployed app on dev + prod Railway, demo video recorded, cost/latency report generated, README updated.

### 5.1 Cost/latency reporting

- [ ] `clinical-copilot/scripts/cost_latency_report.py`:
  - [ ] Query `audit_events` over a date range
  - [ ] Compute p50/p95 latency by step and by worker
  - [ ] Roll up cost by provider
  - [ ] Bottleneck analysis (which spans dominate p95?)
  - [ ] Write to `reports/cost_latency_YYYY-MM-DD.md`
- [ ] Run script over dev and prod data; commit reports

### 5.2 Deploy to dev

- [ ] Push `develop` branch (after merging `feat/w2-multimodal`)
- [ ] Verify dev URL serves W2 endpoints
- [ ] Run `make eval` against dev URL (note: cases hit local APIs but use synthetic patients seeded on dev DB)
- [ ] Smoke test: front-desk-style upload → chart load → extraction → approve → FHIR resource appears

### 5.3 Deploy to prod

- [ ] Merge `develop` to `main`
- [ ] Wait for Railway prod auto-deploy
- [ ] Run pre-deploy checklist (`docs/deploy-checklist.md`)
- [ ] Smoke test prod URL with the same scenario
- [ ] Verify production env vars set (`COPILOT_REQUIRE_IDENTITY_MATCH=true`, all API keys present, `COPILOT_BOOTSTRAP_SECRET` non-default, `COPILOT_FALLBACK_QUEUE_KEY` set)

### 5.4 Demo video

- [ ] Record 3–5 minute walkthrough (PRD requires 3–5 min):
  - [ ] Front desk uploads lab PDF + intake form (simulated by pre-seeding)
  - [ ] Physician opens chart
  - [ ] Drawer extraction renders with bounding-box overlay
  - [ ] Per-document approval + drill-in for a single field rejection
  - [ ] Follow-up Q references both document and guideline citations
  - [ ] Eval results dashboard or terminal output (full `make eval` run summary)
  - [ ] Brief observability tour (Braintrust dashboard or audit event row)

### 5.5 README + docs polish

- [ ] `README.md` — clearly separate W1 baseline behavior from W2 multimodal behavior; "how to run W2 flow" section unambiguous
- [ ] `docs/deploy-checklist.md` — finalized
- [ ] `docs/eval-gate-rehearsal.md` — finalized
- [ ] Setup guide updates for new env vars

### 5.6 Submission package

- [ ] `W2_PRESEARCH.md` — done
- [ ] `W2_ARCHITECTURE.md` — done
- [ ] `W2_BUILD_PLAN.md` — this doc
- [ ] Eval evidence: latest `baselines/master.json` + rehearsal evidence
- [ ] Cost/latency report
- [ ] Demo video link
- [ ] Deployed dev + prod URLs in README

**Done when:** prod URL serves the full W2 flow on synthetic data; demo video reflects deployed behavior; eval gate has been demonstrated to fail on a planted regression.

---

## Cross-cutting tasks (run alongside any stage)

### Audit/observability

- [ ] Per-span cost tracking on every new tool wrapper (Anthropic, Cohere, Postgres, FHIR)
- [ ] Span attributes: `provider`, `model`, `latency_ms`, `tokens_input`, `tokens_output`, `tokens_cached`, `cost_usd`
- [ ] Supervisor-level span aggregates per-worker latency + cost into request total
- [ ] Audit row writes capture all PRD-required fields

### Failure-mode handling

- [ ] Each new tool returns `data | gap`, never raises into the graph
- [ ] Graceful-degradation flags propagate to response metadata (`evidence_degraded`, `retrieval_keyword_only`, `extraction_unavailable`, etc.)
- [ ] Retry-once-then-fail-closed pattern for VLM calls

### Security

- [ ] Cross-patient binding check in `extract_document` runs **before** any VLM call
- [ ] Adversarial test cases (prompt injection, schema poisoning) included in eval
- [ ] PHI scrubber covers all SaaS destinations (Cohere queries, Braintrust spans)

---

## Out of W2 scope (tracked for later)

These are deferred decisions / post-W2 backlog. See `W2_PRESEARCH.md` Appendix C and §16 for full rationale.

- ColQwen2 / multi-vector indexing (PRD stretch)
- Self-hosted OSS VLM (PaddleOCR-VL, GLM-OCR) for cost reduction at volume
- Click-to-source UI for citations (PRD extension)
- Document preview panel (PRD extension)
- Lab trend chart widget (PRD extension)
- Third doc type (referral fax or medication list)
- Eager extraction with OpenEMR upload hook (kills chart-load latency)
- In-app cost/latency admin page
- Postgres backup automation (W1 deferral)
- Key rotation runbook (W1 deferral)
- Real BAA with Anthropic + OpenAI (legal, not engineering)
- Load testing for multi-user clinic

---

## Open questions / decisions to make during build

These were intentionally deferred from the pre-search to "during implementation":

1. **Braintrust eval dashboard integration** — at Stage 4.7, decide whether to wire `braintrust.Eval(...)` (~30–60 min of work) or skip it.
2. **Calibrated critic floor values** — start at `avg ≥ 0.5` and `required ≥ 0.3`; calibrate against eval set once cases are written.
3. **PDF rendering library for drawer overlay** — `pdf.js` is the obvious choice but the drawer is vanilla JS, so verify integration cost during Stage 3.5.
4. **Number of LLM-judge consistency runs** — for `factually_consistent` rubric, run the judge once per case or k-times for stability? Decide during Stage 4.2.
