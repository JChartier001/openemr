# W2_BUILD_PLAN.md — Week 2 Build Plan

> Companion to `W2_ARCHITECTURE.md`. The architecture is the **contract**;
> this is the **execution path** that delivers it.

---

## Status (start of build)

- ✅ `W2_ARCHITECTURE.md` written (~3700 lines), aligned with PRD §§1–7
- ✅ `W2_DEFENSE_DIAGRAMS.md` written (sequence + component diagrams)
- ⚠️ Architecture review identified **15 findings** — most need a doc sweep
  before code starts. Tracked in Phase A.
- ❌ No Week 2 code written yet
- ✅ Week 1 baseline operational on Railway
  (auth, FHIR tool layer, verification, audit DB, Braintrust, ~28-case eval)

---

## Build principles

These are the rules we follow regardless of how the rest of the work
sequences:

1. **Architecture is the contract.** When a phase deviates from
   `W2_ARCHITECTURE.md`, update the doc *first*, then code. Don't drift.
2. **Dependency order, not deadline order.** Phases are sequenced by
   what depends on what. Where two phases are independent, we say so —
   they can run in parallel. Schedule is the user's concern.
3. **Eval gate goes in early.** The 50-case suite + per-rubric
   regression gate is in place *before* most features land, so it can
   catch regressions during development of those features.
4. **One LLM provider.** OpenAI GPT-5.2 for text + vision. Reranker is
   self-hosted (no Cohere). OCR is local Tesseract. The "no new
   external providers" claim has to actually hold.
5. **No clinical-record writes.** The agent reads from OpenEMR and
   writes to the agent's own Postgres. No FHIR Observations,
   QuestionnaireResponses, or lab-module entries are ever written by the
   agent. (Foundation 1 settled in architecture phase.)
6. **Implementation gaps must be reflected in the doc.** When a phase
   uncovers something the architecture didn't specify, the doc gets
   updated in the same change set. The doc and the code never diverge.

---

## Phase summary

| Phase | Name                                | Depends on        | Parallel-safe with |
|-------|-------------------------------------|-------------------|--------------------|
| A     | Architecture doc sweep              | —                 | —                  |
| B     | Foundation code                     | A                 | C                  |
| C     | Eval framework expansion            | A                 | B                  |
| D     | Intake-extractor worker             | B, C              | E                  |
| E     | RAG corpus + retriever              | B, C              | D                  |
| F     | Verifier extension + PHI scrubber   | B                 | D, E (mostly)      |
| G     | Supervisor + multi-agent refactor   | D, E, F           | —                  |
| H     | UI, deploy, demo, cost report       | G                 | —                  |

After Phase A, the dependency graph branches: foundation (B) and the
eval framework (C) run in parallel; the two workers (D, E) run in
parallel after B; verifier work (F) runs alongside D/E; the supervisor
(G) integrates everything.

---

## Phase A — Architecture doc sweep

Address the 15 review findings before code begins. Three sub-phases.

### A1 — Text consistency and contradictions (findings 1, 4, 7, 11, 14, 15)

| Finding | Action                                                                                 |
|---------|----------------------------------------------------------------------------------------|
| 1       | Sweep doc; remove every leftover reference to writing FHIR Observations / clinical records. Confirm exec summary, §3, §11 all match the sidecar-only model. |
| 4       | Add **OpenAI / LLM provider** as an explicit sink in the data-flow table (§9). State that document images leave the agent process under the BAA. |
| 7       | Reconcile audit-event count. Week 2 adds: `SUPERVISOR_ROUTE`, `EXTRACTION_CREATED`, `EXTRACTION_REPLACED`, `EXTRACTION_FAILED`, `RAG_RETRIEVED`, `UNSUPPORTED_FORMAT`. Update §3.4, §5.2, §9.2. |
| 11      | Switch reranker plan from Cohere to **self-hosted cross-encoder** (BGE-reranker-base or ms-marco-MiniLM). Update §6, §10, §11. Remove `COHERE_API_KEY` from env-var list. |
| 14      | Reframe `fhir-tools` as a **tool layer**, not a worker. Topology becomes supervisor + 2 workers (intake-extractor, evidence-retriever) per the PRD. Update §5.1 diagram and §5.2. |
| 15      | Prefix all new env vars with `COPILOT_`: `COPILOT_EMBEDDING_MODEL`, `COPILOT_RERANKER_MODEL`, `COPILOT_VLM_DETAIL`. Update §10. |

### A2 — Sharpen under-specified design (findings 6, 8, 9, 12, 13)

| Finding | Action                                                                                 |
|---------|----------------------------------------------------------------------------------------|
| 6       | Expand `no_phi_in_logs` rubric. Define a **PHI scrubber middleware** applied at every observability sink: Braintrust, Postgres audit (query/response fields), stdout, fallback queue, screenshots. Document the per-sink rule. Update §8, §9. |
| 8       | Citation envelope migration. **Keep** Week 1's `claim` field (the natural-language assertion). **Add** `quote_or_value` (verbatim source text). Both required. Verifier rule: numbers/dates in `claim` must appear in `quote_or_value`. Update §4.1, §7. |
| 9       | Specify the bbox validation strategy concretely. Tesseract OCR runs in parallel with the VLM call; OCR text + word-level bboxes stored in the extractions row. Validation: VLM-claimed quote substring-matches OCR text in the region overlapping the claimed bbox (IoU > 0.5). bbox is **required** when `source_type="document"`, not optional. Update §3.3, §4.1, §3.5. |
| 12      | Clinical-boundary rule for cited recommendations. Agent's own voice cannot use recommendation-shaped language. Cited content **can** quote recommendation language from a source because it's attributed. Verifier rule: scan agent-voice spans for forbidden phrases; allow them inside attributed citation blocks. Response envelope needs a structured representation of "agent voice vs cited content" so the verifier can distinguish (a `segments` array). Update §6, §7. |
| 13      | Eval-gate mechanics. **Where:** `clinical-copilot/eval/thresholds.json` committed in repo. **Last-main:** stored as a CI artifact from the latest passing main-branch run; PR runs download and compare. **Flake:** each case retries up to 3 times; passes if any retry passes the rubric (rubrics are boolean, OR is sound). **Determinism:** temperature=0 for the answer LLM; VLM extractions read from cache; pinned eval seeds. Update §8. |

### A3 — Acknowledge implementation work (findings 2, 3, 5, 10)

| Finding | Action                                                                                 |
|---------|----------------------------------------------------------------------------------------|
| 2       | Document the `attach_and_extract` signature deviation explicitly. PRD asks for `(patient_id, file_path, doc_type)`; we use `(patient_id, document_reference_id, doc_type)` because file storage is delegated to OpenEMR's existing upload UI. Add a paragraph in §3.1 explaining the rationale and that the PRD's `file_path` requirement is satisfied at the OpenEMR boundary. |
| 3       | Add a §10 sub-section listing **MVP code work** required: `FHIRClient.get_binary(reference_id) -> (bytes, str)` method that sends `Accept: */*` instead of `application/fhir+json` and returns raw bytes + mimetype. Currently `fhir_client.py` only returns JSON. |
| 5       | Operational hardening. Add to §9: deployment config sets OpenEMR's PHP log level to suppress `BaseDocumentDownloader` debug payload logs. Document the config setting. |
| 10      | Add a §10 sub-section listing **new dependencies** to add to `pyproject.toml`: `pgvector` (Python client + DB extension), `pytesseract` + `tesseract-ocr` (system package), `pdf2image` + `poppler-utils` (rasterization), `python-docx` + `libreoffice` (Thursday onward), `sentence-transformers` (reranker). Document the Dockerfile changes. |

### Phase A success criteria

- All 15 review findings closed (text edits or doc additions, with cross-references back to the original finding for the defense walk-through).
- Doc sweep with no remaining "agent writes FHIR Observation" wording.
- All env vars use `COPILOT_` prefix.
- Audit event taxonomy lists all Week 2 events explicitly.
- Verifier and citation envelope changes specified concretely enough to implement without re-asking.
- Eval-gate mechanics specified concretely enough to implement.

---

## Phase B — Foundation code

Schemas, fixtures, DB migrations, FHIR client extension, image normalization. Everything downstream depends on these contracts existing.

### B1 — Pydantic schemas

- `clinical-copilot/app/schemas/citation.py`: `Citation` model (Week 1's `CitationEnvelope` extended per §4.1).
- `clinical-copilot/app/schemas/lab.py`: `LabResult`, `LabReport`.
- `clinical-copilot/app/schemas/intake.py`: `Demographics`, `Medication`, `Allergy`, `FamilyHistoryItem`, `IntakeForm`.
- `clinical-copilot/app/schemas/response.py`: `ResponseEnvelope` with the `segments` array (per Phase A2 finding 12).
- Validation tests in `clinical-copilot/tests/Tests/Isolated/Schemas/` covering required fields, citation requirements, bbox requirement for `source_type="document"`.

### B2 — Sample fixture PDFs

Synthetic, never derived from real patients.

- `clinical-copilot/eval/fixtures/sample_lab.pdf` — Quest-style 1-page lab report with 6+ values (HbA1c, lipid panel, fasting glucose, BMP). Realistic layout for bbox testing.
- `clinical-copilot/eval/fixtures/sample_intake.pdf` — primary-care annual intake form. Demographics, chief concern, current meds, allergies, family history.
- `clinical-copilot/eval/fixtures/sample_intake.png` — same intake form as a phone-photo style PNG for the image-format test path.
- `clinical-copilot/eval/fixtures/README.md` — provenance ("synthetic, hand-built, never PHI") + per-fixture description.

### B3 — Database migrations

- `clinical-copilot/sql/extractions_init.sql` — `extractions` table per §3.4 of the architecture (append-only, versioned, indexed on `document_reference_id` × `is_current`).
- `clinical-copilot/sql/rag_init.sql` — `CREATE EXTENSION vector;` + `guideline_chunks` table with `tsvector` (sparse) and `vector(1536)` (dense) columns + HNSW index.
- `clinical-copilot/sql/audit_event_types.sql` — extend the audit event-type enum/constraint to include the new Week 2 types (per A1 finding 7).
- Update `clinical-copilot/app/audit/models.py` `EventType` enum to match the SQL.

### B4 — FHIR client extension

- `app/tools/fhir_client.py`: add `async def get_binary(reference_id: str) -> tuple[bytes, str]` that sends `Accept: */*` and returns `(bytes, content_type)`.
- Tests under `clinical-copilot/tests/Tests/Isolated/Tools/test_fhir_client_binary.py` covering OK case, 404, wrong content-type.

### B5 — Image normalization utility

- `app/extraction/normalize.py`: `normalize_to_images(data: bytes, mimetype: str) -> list[PageImage]`.
- MVP support: `application/pdf`, `image/png`, `image/jpeg`, `image/tiff`. Raises `UnsupportedFormatError` for anything else.
- Uses `pdf2image` for PDF rasterization, PIL for image formats.
- Tests for each supported format + the unsupported path.

### Phase B success criteria

- All schemas pass validation tests.
- `attach_and_extract` cannot be implemented yet (no VLM wiring), but every contract it depends on (schemas, FHIR binary fetch, normalize) exists and is tested.
- DB migrations run cleanly against the existing audit Postgres.

---

## Phase C — Eval framework expansion

Get the gate functioning *before* Phase D so it catches regressions in real time.

### C1 — Per-rubric regression gate

- `clinical-copilot/eval/thresholds.json` — per-rubric absolute pass thresholds and the universal 5%-regression delta.
- Extend `eval/run_eval.py` to:
  - Run the 5 boolean rubrics on every case.
  - Aggregate per-rubric pass rates.
  - Compare against `thresholds.json` (absolute) and `last_main_results.json` (regression).
  - Exit non-zero if any rubric drops below absolute threshold or by more than 5 percentage points.

### C2 — CI artifact for `last_main`

- `.github/workflows/clinical-copilot.yml`: on a successful main-branch run, upload `last_main_results.json` as an artifact.
- On PR runs, download the latest main artifact and pass to `run_eval.py` as the regression baseline.
- If no artifact exists yet (first run), absolute thresholds are the only gate.

### C3 — Flake handling

- Each case wrapped with up to 3 retries.
- A case passes the rubric if any retry passes (boolean rubrics → OR is sound).
- Pinned random seed in fixtures; temperature=0 for the answer LLM in eval mode.

### C4 — Pre-commit hook scope

- Update `.pre-commit-config.yaml` to run only the **fast** rubrics (`schema_valid`, `no_phi_in_logs`) on changed Python/SQL files locally. Full eval runs in CI.

### C5 — Regression-canary cases

- 3–5 cases under `eval/regression_canaries/` that pass *only because* a specific guard is in place (e.g., a case that would pass if the verifier silently accepted an uncited claim). These exist so that if someone weakens a guard, the canary fails loudly. Direct response to the PRD's "we will introduce a regression" hard gate.

### Phase C success criteria

- The full 50-case eval framework is in place (cases themselves are added incrementally in D/E/F).
- A deliberate weakening of the verifier in a feature branch causes a canary to fail and the PR to block.
- `thresholds.json` is committed and CI references it.

---

## Phase D — Intake-extractor worker

Single-document extraction working end-to-end. Cache, VLM, OCR cross-check, persistence.

### D1 — VLM call wrapper

- `app/extraction/vlm_extractor.py`: `extract_lab(images, doc_metadata) -> LabReport`, `extract_intake(images, doc_metadata) -> IntakeForm`.
- System prompts in `app/extraction/prompts/` (separate files per doc_type so they're versioned).
- Strict JSON output via OpenAI's response-format support.
- `strategy_version` computed from `(prompt_version, schema_version, vlm_model)`.

### D2 — OCR cross-check

- `app/extraction/ocr_check.py`: `validate_extraction(extraction, page_images) -> ValidatedExtraction`.
- Run Tesseract on each page → word-level bboxes + text.
- For each VLM-claimed fact: compute IoU with OCR-word bboxes; check substring match of `quote_or_value` against OCR text in that region.
- Failed fields dropped (or marked `confidence=low` per policy); audit event.

### D3 — Cache lookup + persistence

- `app/extraction/cache.py`: `find_current(doc_ref_id, strategy_version) -> Extraction | None`, `persist(extraction)`.
- Lookup uses the `is_current = true` partial index from B3.
- Persist supersedes the previous current row in the same transaction.

### D4 — `attach_and_extract` tool

- `app/tools/attach_and_extract.py` — composes B4 (binary fetch) + B5 (normalize) + D1 (VLM) + D2 (OCR check) + D3 (cache) per §3.1 of the architecture.
- Subject-match check (`DocumentReference.subject` = `patient_id`) before any VLM call.
- Registered as a LangChain `@tool` in `app/agents/llm_tools.py`.

### D5 — Eval cases for extraction (~20 cases)

- 10 lab cases: schema validation, bbox required, abnormal flag handling, missing-page handling, low-confidence drop.
- 10 intake cases: schema validation, allergy/med extraction, family-history capture, chief-concern capture, ambiguous-handwriting refusal.
- All under the `schema_valid`, `citation_present`, `factually_consistent` rubrics.

### Phase D success criteria

- Sample lab + intake fixtures extract cleanly end-to-end on a fresh DB.
- Cache hit on a re-run returns identical results sub-50ms.
- Strategy version bump invalidates cache and re-runs.
- A deliberate VLM-output corruption (test) is caught by the OCR cross-check.
- 20 extraction eval cases all pass; canary cases fail when guards are weakened.

---

## Phase E — RAG corpus + retriever

Parallel-safe with Phase D.

### E1 — Corpus assembly

- `clinical-copilot/rag/corpus/`:
  - `usptsf/` — selected screening recommendations, version-tagged.
  - `ada/` — Standards of Care 2025/2026 sections relevant to primary-care diabetes management.
  - `jnc8/` — hypertension thresholds and treatment.
  - `acc-aha/` — lipid management.
- Each chunk: ~500 tokens, with frontmatter (`source`, `version`, `section`, `retrieved_date`).
- `corpus/README.md` documents provenance and licensing posture.

### E2 — Indexer

- `clinical-copilot/rag/index.py`: reads `corpus/`, embeds with `text-embedding-3-small`, upserts into `guideline_chunks` (tsvector + pgvector both populated).
- One-shot script run during deploy or via Makefile target.

### E3 — Hybrid retrieval

- `app/rag/retriever.py`:
  - `bm25_search(query, k=25)` via Postgres FTS (`ts_rank_cd` over `tsvector`).
  - `vector_search(query, k=25)` via pgvector cosine distance.
  - `merge_rrf(bm25_results, vector_results)` — Reciprocal Rank Fusion to a deduplicated candidate set.

### E4 — Self-hosted reranker

- `app/rag/reranker.py`: loads `BAAI/bge-reranker-base` (or `ms-marco-MiniLM-L-12-v2`) at startup; scores each candidate; returns top 5.
- Ships in the Docker image; CPU-only at our scale.
- Fallback path: if model fails to load, return merged top-5 without rerank, log degradation.

### E5 — Eval cases for retrieval (~10 cases)

- 5 cases where the top-5 must include a specific known chunk (gold-standard retrieval).
- 3 cases that test the reranker actually improves over RRF alone.
- 2 out-of-corpus cases (e.g., CKD): top-1 reranker score must be below threshold and trigger no-evidence flag.

### Phase E success criteria

- 150 chunks indexed and queryable.
- Top-5 recall on gold cases ≥ 0.9.
- Out-of-corpus queries reliably trigger the no-evidence flag.
- Reranker fallback works (verified by deliberately failing model load).

---

## Phase F — Verifier extension + PHI scrubber

Generalize Week 1's verifier; add the PHI scrubber middleware.

### F1 — Citation envelope migration

- Update `app/agents/envelope.py`: `Citation` model has both `claim` (Week 1) and `quote_or_value` (Week 2) as required fields.
- Migration of existing Week 1 envelope shapes (audit DB has historical rows): backfill is read-side compatibility — old rows missing `quote_or_value` are tolerated by the Verifier (loaded as legacy) and never produced going forward.

### F2 — Source-existence check generalized

- `app/guardrails/verify_middleware.py`: extend the source-existence check to handle three source types:
  - `fhir` → already retrieved during this request (Week 1)
  - `document` → matches a `DocumentReference` whose extraction was loaded
  - `guideline` → matches a chunk id in the retriever's top-5 for this turn

### F3 — Clinical-boundary check refined

- Verifier scans only the **agent-voice segments** of the response envelope for forbidden phrases (per Phase A2 finding 12).
- Cited-content segments may contain those phrases (because they're attributed).
- Add eval cases that exercise both directions: agent-voice "indicates" → blocked; cited "ADA: indicates" → allowed.

### F4 — PHI scrubber middleware

- `app/observability/phi_scrubber.py`: regex + name-list scrubber.
- Applied at every observability sink: Braintrust span, audit DB write (query/response fields), stdout formatter, fallback queue, error logs.
- Configured via `COPILOT_PHI_NAME_LIST` env var.
- The `no_phi_in_logs` eval rubric runs the scrubber's tests against fixed-string injection cases.

### F5 — Eval cases for verification + PHI (~15 cases)

- 5 verifier cases: source existence (each source type), cross-patient, completeness.
- 5 clinical-boundary cases: agent-voice vs cited content distinction.
- 5 `no_phi_in_logs` cases: name-in-Braintrust-span (must scrub), name-in-audit-DB (allowed — PHI store), name-in-stdout (must scrub).

### Phase F success criteria

- Verifier blocks the same Week 1 cases it always did, **plus** all the new Week 2 cases.
- A deliberate name leak into Braintrust is caught by `no_phi_in_logs`.
- Citation envelope migration tested with both legacy and new envelopes.

---

## Phase G — Supervisor + multi-agent refactor

Stitch the workers under a Supervisor. This is the topology change that makes the Week 1 graph become Week 2.

### G1 — Supervisor node

- `app/agents/supervisor.py`: LangGraph node whose system prompt is the routing contract from §5.2.
- Input: current state (messages, attached docs, extracted facts, retrieved evidence).
- Output: a structured routing decision `{next: 'fhir-tools' | 'intake-extractor' | 'evidence-retriever' | 'finalize', rationale: str}`.
- Each decision writes a `SUPERVISOR_ROUTE` audit event.

### G2 — Worker registration

- `intake-extractor` and `evidence-retriever` are LangGraph nodes that wrap the Phase D and Phase E entry points.
- `fhir-tools` is **not** a worker — it's the existing tool-bound LangChain tool list, callable by the Supervisor or any worker (per §5.1, post-A1).
- The Week 1 5-node chain (`AUTHORIZE → CALL_TOOLS → GENERATE → VERIFY → LOG_COMPLETED`) is collapsed: `AUTHORIZE` stays as a pre-supervisor gate; `CALL_TOOLS` becomes "Supervisor calls fhir-tools"; `GENERATE` and `VERIFY` are the post-routing finalize node and the Week 1 verifier (now extended).

### G3 — First-turn opener

- New supervisor prompt rule: on the first turn for a patient, inspect recent unextracted `DocumentReference`s. Surface them in the response without auto-extracting, *unless* the user's first message also asks an extraction-relevant question.
- Multi-turn checkpointer (Week 1 H.4) carries `attached_documents` state across turns.

### G4 — Eval cases for end-to-end flow (~10 cases)

- The full Maria-style scenario: open chart, ask "what should I pay attention to," verify all three workers fire, citations from all three sources, verifier passes, response renders.
- Multi-turn: turn 2 cache-hits, no VLM call.
- Routing-correctness: specific question about chart data should not trigger extraction.

### Phase G success criteria

- The Maria scenario walks end-to-end on the Tuesday MVP fixture set.
- Multi-turn conversation reuses the cache; per-turn cost report shows VLM=$0 for turns 2..N.
- Routing rationale visible in audit DB with structured fields.

---

## Phase H — UI, deploy, demo, cost report

### H1 — Drawer click-to-source UI

- `interface/copilot/drawer.js` extension:
  - Render citation superscripts as clickable elements.
  - On click, dispatch by `source_type` to one of three views.

### H2 — PDF.js preview with bbox overlay

- For `source_type="document"`: load PDF.js, render the page at the citation's `page_or_section`, overlay a translucent rectangle at the citation's `bbox`.
- PDF served through OpenEMR's existing document download endpoint with the user's existing OAuth scope. No new authorization surface.

### H3 — FHIR resource and guideline-chunk views

- For `source_type="fhir"`: render the FHIR resource details (resource type, id, key fields).
- For `source_type="guideline"`: render the chunk text with full source attribution.

### H4 — Deploy to Railway

- Update `clinical-copilot/Dockerfile` with the Phase A3 dependency additions (Tesseract, poppler-utils, sentence-transformers model bake-in).
- Update `clinical-copilot/RAILWAY_DEPLOY.md` with the new env vars, the `rag/index.py` one-shot, and the OpenEMR PHP log-level config.
- Smoke test: deploy, run a Maria-style scenario in production.

### H5 — Cost and latency report

- `clinical-copilot/COST_AND_LATENCY.md`:
  - p50 / p95 latency per step, per turn, end-to-end.
  - Per-turn cost broken down: VLM, embeddings, LLM (generate/verify), reranker.
  - Cost-per-conversation vs cost-per-turn (the cache benefit).
  - Bottleneck analysis.
- Data drawn from the audit DB and Braintrust over the eval suite.

### H6 — Demo video

- 3–5 minute screen recording: Donna's chart open → ask the question → see the response → click 2 citations (one document, one guideline) → ask a follow-up (cache hit) → show a CI run with the regression canary failing.

### Phase H success criteria

- Click-to-source works for all three citation types.
- Bbox overlay renders correctly on the sample lab PDF.
- Production deploy passes the same eval gate as local.
- Cost/latency report has actual numbers, not placeholders.
- Demo video shows the Maria scenario plus the regression-canary failing.

---

## Critical files map

### New (created in Week 2)

```
W2_ARCHITECTURE.md                                    (Phase A)
W2_BUILD_PLAN.md                                      (this file)
W2_DEFENSE_DIAGRAMS.md                                (already done)

clinical-copilot/
├── app/
│   ├── schemas/
│   │   ├── citation.py                               (B1)
│   │   ├── lab.py                                    (B1)
│   │   ├── intake.py                                 (B1)
│   │   └── response.py                               (B1)
│   ├── extraction/
│   │   ├── normalize.py                              (B5)
│   │   ├── vlm_extractor.py                          (D1)
│   │   ├── ocr_check.py                              (D2)
│   │   ├── cache.py                                  (D3)
│   │   └── prompts/
│   │       ├── lab_pdf_v1.txt                        (D1)
│   │       └── intake_form_v1.txt                    (D1)
│   ├── rag/
│   │   ├── retriever.py                              (E3)
│   │   ├── reranker.py                               (E4)
│   │   └── strategy.py                               (E1)
│   ├── agents/
│   │   └── supervisor.py                             (G1)
│   ├── tools/
│   │   └── attach_and_extract.py                     (D4)
│   └── observability/
│       └── phi_scrubber.py                           (F4)
├── rag/
│   ├── corpus/                                       (E1)
│   └── index.py                                      (E2)
├── sql/
│   ├── extractions_init.sql                          (B3)
│   ├── rag_init.sql                                  (B3)
│   └── audit_event_types.sql                         (B3)
├── eval/
│   ├── thresholds.json                               (C1)
│   ├── regression_canaries/                          (C5)
│   ├── fixtures/
│   │   ├── sample_lab.pdf                            (B2)
│   │   ├── sample_intake.pdf                         (B2)
│   │   └── sample_intake.png                         (B2)
│   ├── test_extraction.py                            (D5)
│   ├── test_retrieval.py                             (E5)
│   ├── test_verification.py                          (F5)
│   ├── test_phi_logs.py                              (F5)
│   └── test_end_to_end.py                            (G4)
└── COST_AND_LATENCY.md                               (H5)

interface/copilot/
└── (drawer.js extensions)                            (H1, H2, H3)
```

### Modified (Week 1 files extended in Week 2)

```
clinical-copilot/
├── app/
│   ├── agents/
│   │   ├── envelope.py                               (F1 — citation extension)
│   │   ├── graph.py                                  (G2 — refactor under supervisor)
│   │   └── llm_tools.py                              (D4 — register attach_and_extract)
│   ├── audit/
│   │   └── models.py                                 (B3 — new event types)
│   ├── tools/
│   │   └── fhir_client.py                            (B4 — get_binary method)
│   ├── guardrails/
│   │   └── verify_middleware.py                      (F2, F3 — generalized checks)
│   └── config.py                                     (A1, A3 — new COPILOT_ env vars)
├── eval/
│   └── run_eval.py                                   (C1 — per-rubric regression gate)
├── pyproject.toml                                    (A3 — new deps)
└── Dockerfile                                        (H4 — Tesseract, poppler, model)

.github/workflows/clinical-copilot.yml                (C2 — last_main artifact)
.pre-commit-config.yaml                               (C4 — fast-rubric scope)
```

---

## Decisions resolved (2026-05-04, after Phase A)

1. **Sample fixture authorship.** User has a couple of synthetic PDFs already; agent generates additional fixtures *after* code is in place (so we know what the extractor needs). Phase B2's "draft synthetic fixtures" task downscoped accordingly; expanded fixture authoring deferred until Phase D's first eval cases reveal what's missing.
2. **Reranker model.** **`BAAI/bge-reranker-base`** (~280 MB, higher quality). Locked.
3. **VLM cost cap per document.** **Warning-only** for MVP. Per-document cost is logged; if any single extraction exceeds a configurable threshold (`COPILOT_VLM_COST_WARN_USD`, default `$0.10`), an `EXTRACTION_HIGH_COST` audit event fires but the extraction proceeds. Hard cap added later only if the cost/latency report shows it's needed.

---

## Out of scope

Per the architecture's "explicit deferrals" list (§11), these are NOT in this build plan:

- ColQwen2 / multi-vector indexing
- Critic agent (extension)
- Third document type (referral fax, medication list)
- Lab trend chart widget
- Query rewriting / contextual retrieval
- Portal QuestionnaireResponse intake reader (third intake path)
- DOCX/HTML support beyond the rasterize-via-LibreOffice fallback (extension)

If any of these come up during the build, they get a separate plan and a separate code path. They do not creep into Week 2 scope.
