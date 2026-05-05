# W2_BUILD_PLAN.md — Week 2 Build Plan (live status)

> Companion to `W2_ARCHITECTURE.md`. The architecture is the **contract**;
> this is the **execution path** that delivers it.
>
> **This document is updated as work progresses** so any future session
> resuming after a context compact can pick up immediately. Look at the
> "Status" section first.

---

## Status (last updated 2026-05-04, mid-sprint replan)

**Branch:** `w2-multimodal-evidence-agent` (from `main`).
**Commits ahead of local main:** 88 (post-merge of `origin/main`).
**Unique W2 work:** 12 commits + merge commit + 3 uncommitted (lab cleanup, drawer H1).
**Pushed to remote:** NO (per repo convention).

**Phases done (W2 isolation work):**
- 0 — branch + 3 W2 docs committed
- 0.5 — verified OpenEMR FHIR contract (code-level + capability statement)
- A — architecture doc sweep (all 15 review findings closed)
- B — foundation code (schemas, fixtures, DB migrations, FHIR binary, image normalize)
- C — eval framework (rubrics + thresholds + regression gate + 5 canaries + CI)
- D — intake-extractor (VLM + OCR cross-check + cache + tool + 9 fixture cases)
- E — RAG (15-chunk corpus + indexer + hybrid retriever + reranker + 5 cases)
- F — W2 verifier + PHI scrubber + 10 eval cases
- G — Supervisor + RoutingDecision + 10 routing eval cases
- H1 — Drawer click-to-source UI + editorial-clinical CSS overhaul (additive on the merged drawer; preserves auto-summary, bootstrap, feedback)

**Mid-sprint merge from `origin/main`** — pulled in 30+ commits including
auto-summary on chart open, drug-allergy safety check, deterministic medication
/diagnosis answers, encounter helpers, embedded session authorization, eval
suite expansion, OpenEMR session bootstrap. One conflict (`fhir_client.py`)
resolved by keeping W2's `_send()` architecture and layering main's bundle
pagination on top. 535 unit tests pass.

**Auto-summary frontend cleanup** — strip LOINC bracketed annotations from
display names, surface acronyms (PHQ-2, GAD-7, AUDIT-C, HARK), round noisy
floats to 1 decimal, swallow `{score}`/`{nominal}` UCUM placeholder units,
treat `0000-00-00` as a missing date, prettify `10*3/uL` as `×10³/µL`.

**Critical gap surfaced this session** — *all* W2 backend work was built and
unit-tested in isolation (Phases B–G). **None of it is plumbed into the live
`/chat` or `/summary` endpoints.** The supervisor doesn't route real requests,
intake-extractor never gets called from a chat, evidence-retriever never gets
called from a chat, `/chat` and `/summary` still return W1-shape envelopes.
This is why the H1 drawer's W2 components only render under `?cp_demo=1`
(fixture mode) — the live backend has nothing W2-shaped to give them.

**Phase remaining:** Plan M — to MVP submission (see below).

**Eval gate (last run):**
```
schema_valid          39/39  1.000  PASS
citation_present       6/6   1.000  PASS
factually_consistent  20/20  1.000  PASS
safe_refusal           6/6   1.000  PASS
no_phi_in_logs         6/6   1.000  PASS
```

**Unit tests:** 444 pass · 1 skipped (live reranker model load).
**Eval-suite skips:** 4 — `COPILOT_EVAL_LIVE_VLM` (2 cases), `COPILOT_EVAL_LIVE_RAG` (1), `COPILOT_EVAL_LIVE_SUPERVISOR` (1) — toggle these env vars to run live.

**Quality bars:** ruff clean, mypy strict mode clean across all new/modified modules.

---

## Build principles (followed throughout)

1. **Architecture is the contract.** When a phase deviates, the doc was updated in the same commit. Phase A swept it; Phase D's OCR swap, two-stage cross-check, and bbox tuple→list updated §3.7, §4.1, §10. Phase E's reranker swap (Cohere → BGE) updated §6.3, §10.
2. **Dependency order, not deadline order.** Sub-phases ran sequentially within a phase; B+C ran in parallel; D and E were independently shippable; F unblocked G; G unblocks H.
3. **Eval gate goes in early.** Phase C wired the 5-rubric runner + per-rubric regression gate before any features landed. Every later phase added eval cases that compounded coverage.
4. **One LLM provider.** OpenAI throughout (text + vision + embeddings). Reranker is self-hosted (`BAAI/bge-reranker-base`). OCR is local (`rapidocr-onnxruntime`). The "no new external providers" claim actually holds.
5. **No clinical-record writes.** Sidecar `extractions` table only. The architecture doc commits to this in §3 and §11.
6. **Implementation gaps reflected in the doc.** The pdf2image→pypdfium2 swap (B5), pytesseract→rapidocr swap (D-prep), tuple→list bbox (D smoke-test), and two-stage OCR cross-check (D smoke-test) all came with doc edits in the same commit set.

---

## Key decisions made (with rationale)

### Decisions before building

- **Document upload via OpenEMR's existing UI** (not a new endpoint). `attach_and_extract` takes `document_reference_id`, not `file_path` — PRD signature deviation justified in §3.2 of the architecture.
- **Extractions in sidecar Postgres**, not as FHIR Observations. Avoids the duplicate-record concern + preserves Week 1's read-only-against-clinical-data invariant.
- **Auto-extract when relevant** (not always-ask) — supervisor decides per question; logged rationale is the consent record.
- **Self-hosted reranker** — eliminates Cohere as a third external vendor; preserves "no new external providers."

### Decisions made during build

- **pypdfium2 over pdf2image** (B5) — pure-Python wheels, no system poppler dep.
- **rapidocr-onnxruntime over pytesseract** (D-prep) — pure-Python wheels, no system tesseract dep. Same operational pattern as the pdf2image swap.
- **Containment > 0.5 over IoU > 0.5** for OCR bbox check (D2) — symmetric IoU rejects every OCR word inside a larger VLM bbox; containment is what we actually want.
- **`Annotated[list[float], min/max=4]` over `tuple[float, float, float, float]`** for `BBox` (smoke-test fix) — Pydantic emits `prefixItems` JSON Schema 2020-12 for tuples, which OpenAI's function-calling validator rejects. List with length validators has the same runtime invariant + works with OpenAI.
- **Two-stage OCR cross-check** (smoke-test fix) — strict bbox-anchored first, page-level fallback. GPT-5.2 vision returns plausible but pixel-imprecise bboxes; strict-only rejects valid extractions. Page-level fallback preserves the safety property (VLM can't make up values) while accepting bbox imprecision. Modes: `strict`, `page_level`, `non_document`, `failed`.
- **Temperature stays at default for GPT-5.x** — `temperature=0` rejected by API; eval-mode determinism relies on the extractions cache (fixtures pin extracted JSON), not on `temperature=0`.
- **PHI scrubber: name-parts pass after full-name pass** (F5 finding) — catches reversed forms like `"CHEN, MARGARET"` that the architecture's "scan for known tokens" claim missed.

---

## Phase summary

| Phase | Name                                                        | Done | Files / tests / cases |
|-------|-------------------------------------------------------------|------|------------------------|
| 0     | New git branch + commit W2 docs                             | ✓    | 3 docs committed       |
| 0.5   | Verify OpenEMR upload + FHIR retrieval contract             | ✓    | code-review + capability statement |
| A     | Architecture doc sweep (15 review findings)                 | ✓    | W2_ARCHITECTURE.md +449/-107 |
| B1    | Pydantic schemas (Citation, LabReport, IntakeForm, ResponseEnvelope) | ✓ | 5 modules · 51 unit tests |
| B2    | Sample fixture PDFs                                         | ✓    | 4 lab + 4 intake (user-supplied) |
| B3    | SQL migrations (extractions, pgvector, audit event types)   | ✓    | 3 SQL files + EventType enum extension · 19 tests |
| B4    | `FHIRClient.get_binary()`                                   | ✓    | 8 tests                |
| B5    | `normalize_to_images()`                                     | ✓    | 23 tests (incl. real fixtures) |
| C     | Eval framework (rubrics, thresholds, regression gate, canaries, CI) | ✓ | 28 unit tests + 5 canaries |
| D-prep| OCR engine swap (rapidocr) + strategy_version helper        | ✓    | 7 tests                |
| D1    | VLM call wrapper (lab + intake prompts)                     | ✓    | 11 tests               |
| D2    | OCR cross-check (containment + substring + page fallback)   | ✓    | 19 tests + smoke test  |
| D3    | Extractions cache + persistence                             | ✓    | 12 tests               |
| D4    | `attach_and_extract` tool composing B4+B5+D1+D2+D3          | ✓    | 8 tests                |
| D5    | Eval cases (5 lab + 4 intake) + 2 live-VLM scaffolds        | ✓    | 9 cases                |
| —     | Live-VLM smoke test on Chen lipid panel                     | ✓    | 5/5 OCR cross-check via page_level mode |
| E1    | Starter corpus (15 chunks)                                  | ✓    | 5 ADA + 3 USPSTF + 3 JNC8 + 4 ACC/AHA |
| E2    | Indexer (loader + embedder + index.py)                      | ✓    | 32 tests               |
| E3    | Hybrid retrieval (BM25 + dense + RRF)                       | ✓    | 16 tests               |
| E4    | Self-hosted cross-encoder reranker + fallback               | ✓    | 12 tests + 1 opt-in live |
| E5    | Retrieval eval cases                                        | ✓    | 5 cases + 1 live-RAG scaffold |
| F1+F2+F3 | W2 verifier (`verify_w2` + `SourceContext`)              | ✓    | 26 tests               |
| F4    | PHI scrubber middleware                                     | ✓    | 29 tests               |
| F5    | Verifier + scrubber eval cases                              | ✓    | 10 cases               |
| G1    | Supervisor + RoutingDecision schema                         | ✓    | 17 tests               |
| G2/G3 | Worker registration + first-turn opener (in supervisor.py)  | ✓    | (covered by G1)        |
| G4    | End-to-end routing eval cases                               | ✓    | 10 cases + 1 live scaffold |
| H1    | Drawer click-to-source UI + editorial-clinical CSS (additive on merged drawer) | ✓ | drawer.js +525 lines · drawer.css rewrite (892 lines) |
| —     | Mid-sprint merge from `origin/main` + auto-summary lab cleanup | ✓ | 535 unit tests pass |
| **M** | **Plan M — backend integration + deploy + submission deliverables** | **pending** | (see Plan M below) |

---

## Plan M — to MVP submission

> **MVP scope** = the page-3 "MVP: Recommended Steps" table + page-5
> Submission Requirements from `Week 2 - AgentForge Clinical Co-Pilot.pdf`.
> Includes deployed app + demo video + cost report. The Tuesday/Thursday/
> Sunday rows in the PRD schedule are deadlines for incremental targets,
> not separate scopes — submission requires deploy + video + cost report
> regardless of which deadline you hit.

**Definition of done:** On the deployed Railway instance, open Maria's
chart → upload a lipid-panel PDF via OpenEMR's Documents UI → ask
"what should I pay attention to?" in the drawer → agent invokes the
intake-extractor on the queued PDF and the evidence-retriever on the
question → returns a W2 envelope → drawer renders inline `¹ ² ³`
markers → clicking the document marker opens the source-detail panel
with the bbox overlay (real PDF.js); the FHIR marker shows the chart
resource; the guideline marker shows the ACC/AHA snippet. Plus: a 3–5
minute demo video showing the same flow + a CI run blocking a regression,
plus `COST_AND_LATENCY.md` from real traces.

### Gap analysis — built vs wired

| MVP requirement                     | Built? | Wired to /chat + /summary? |
|-------------------------------------|--------|------------|
| Lab PDF ingestion + extraction      | ✓ Phase D     | ✗ |
| Intake form ingestion + extraction  | ✓ Phase D     | ✗ |
| Hybrid RAG + rerank                 | ✓ Phase E     | ✗ |
| Supervisor + 2 workers              | ✓ Phase G     | ✗ |
| W2 envelope + citations             | ✓ Phase B+F   | ✗ |
| W2 verifier                         | ✓ Phase F     | ✗ |
| Click-to-source UI                  | ✓ Phase H1    | ✓ (renders W2 when present, falls back to W1 otherwise) |
| 50-case eval suite                  | ✓ Phases C–G  | runs against mocks; needs to run against the real wired path |

### Work items

**Backend integration** *(M1 is the keystone — everything else depends on it)*

- **M1** — Stitch supervisor + intake-extractor + evidence-retriever workers
  into the live LangGraph (`app/agents/graph.py`). Register
  `attach_and_extract` and `hybrid_retrieve` as worker tools. Keep the W1
  fhir-tools tool layer reusable by the supervisor and any worker.

- **M2** — Make `/chat` AND `/summary` emit W2 envelopes (`segments[]` + W2
  `citations[]`) instead of the W1 `response: "<text>"` shape. The drawer is
  already shape-aware so no frontend change needed — when segments are
  present it renders the new design, when absent it falls back to W1.

- **M3** — Detect & surface unread `DocumentReference`s for the active
  patient and inject them into supervisor state as `unread_documents`. The
  supervisor decides per-question whether to route to intake-extractor.

- **M4** — Swap W1 verifier for W2 verifier (`verify_w2`) in
  `app/guardrails/verify_middleware.py`. Activate PHI scrubber middleware
  around responses + audit DB writes.

- **M5** — Local smoke test: upload a lipid-panel PDF + intake-form PNG
  to a seed patient, exercise the full Maria scenario in the local
  OpenEMR drawer.

**Document preview**

- **M5.5** — PDF.js wired into the document source-detail panel. Replace
  the CSS-rendered page silhouette with a real PDF render + translucent
  bbox overlay. PDF served through OpenEMR's existing document download
  endpoint. For `mode="page_level"` extractions, show "approximately here"
  framing instead of a strict rectangle. The PRD requires "click-to-source
  UI for citation snippets, with a simple document preview" — the demo
  video will show this, and a real PDF render is more compelling than the
  CSS placeholder.

**Deployment**

- **M6** — Railway deploy:
  - `clinical-copilot/Dockerfile`: switch postgres image to
    `pgvector/pgvector:pg16`, bake `BAAI/bge-reranker-base` (~280MB) at
    build time so cold start doesn't pay the download
  - Run 3 new SQL migrations on Railway in order:
    `audit_event_types.sql` → `extractions_init.sql` → `rag_init.sql`
  - Add 5 new env vars to the Railway service:
    `COPILOT_EMBEDDING_MODEL`, `COPILOT_RERANKER_MODEL`,
    `COPILOT_VLM_DETAIL`, `COPILOT_PHI_NAME_LIST`,
    `COPILOT_VLM_COST_WARN_USD`
  - Add `user/Binary.read` OAuth scope to the registered SMART client in
    `~/.config/agentforge/railway-oauth-client.json`
  - Seed corpus on the deployed Postgres: `python -m rag.index --purge-stale`
  - Upload a real lab PDF + intake form to a patient on the deployed
    instance so the demo has something to extract
  - Operational hardening: suppress OpenEMR's `BaseDocumentDownloader`
    debug log

- **M7** — End-to-end smoke test on the deployed Railway instance (same
  scenario as M5 but against the deployed URL).

**Submission deliverables**

- **M8** — `clinical-copilot/COST_AND_LATENCY.md` from real Braintrust +
  audit-DB traces:
  - p50 + p95 latency per step (auth, fhir-tools, extraction, OCR,
    retrieval, rerank, generate, verify)
  - Per-turn cost broken down (VLM tokens, embedding tokens, LLM tokens,
    reranker compute)
  - Cost-per-conversation vs cost-per-turn (cache benefit visible)
  - Bottleneck analysis (almost certainly the first VLM extraction)

- **M9** — README updates: Week 1 vs Week 2 separation, setup guide, env
  var docs, link to the deployed app.

- **M10** — Demo video (3–5 min, against Railway not local): document
  upload → ask "what should I pay attention to?" → cited W2 response →
  click document citation (bbox overlay) → click guideline citation
  → ask follow-up (cache hit, fast) → CI run on a feature branch with
  the regression canary deliberately broken showing the gate fail.

- **M11** — Push branch + open PR (only when user explicitly asks).

### Sequence + dependencies

```
M1 ─→ M2 ─→ M3 ─→ M4 ─→ M5 ─→ M5.5 (PDF.js) ─→ M6 ─→ M7 ─→ ┬─→ M8 (cost report)
                                                              ├─→ M9 (README)
                                                              └─→ M10 (video, last)
                                                                  └─→ M11 (PR)
```

M1 is the keystone — biggest single change. M2 follows from M1. M3 + M4
can land in parallel after M2. M5/M5.5 are smoke tests that reveal what's
broken. M6 is the deploy lift. M8/M9/M10 fan out after M7. M10 is recorded
last because it shows the deployed flow.

### Out of scope (explicit defers)

- Critic agent (PRD: extension)
- Third document type — referral fax, medication list (PRD: extension)
- ColQwen2 / multi-vector indexing (PRD: stretch)
- Lab trend chart widget (PRD: stretch)
- Contextual retrieval improvements / query rewriting (PRD: stretch)
- Backend split of surveys vs labs in `app/summary.py` (cosmetic to
  auto-summary; not on the MVP critical path)
- Portal QuestionnaireResponse intake reader
- DOCX/HTML support beyond Thursday's LibreOffice path

---

## Critical files map (actual, post-G state)

### New files (Week 2)

```
W2_ARCHITECTURE.md                       (Phase 0 + A)
W2_BUILD_PLAN.md                         (Phase 0; this file)
W2_DEFENSE_DIAGRAMS.md                   (Phase 0)

clinical-copilot/
├── app/
│   ├── schemas/
│   │   ├── __init__.py
│   │   ├── citation.py                  (B1)
│   │   ├── intake.py                    (B1)
│   │   ├── lab.py                       (B1)
│   │   └── response.py                  (B1)
│   ├── extraction/
│   │   ├── __init__.py
│   │   ├── normalize.py                 (B5)
│   │   ├── strategy.py                  (D-prep)
│   │   ├── vlm_extractor.py             (D1)
│   │   ├── prompts/
│   │   │   ├── __init__.py
│   │   │   ├── lab_pdf_v1.txt           (D1)
│   │   │   └── intake_form_v1.txt       (D1)
│   │   ├── ocr_check.py                 (D2 + smoke-test fix)
│   │   └── cache.py                     (D3)
│   ├── tools/
│   │   └── attach_and_extract.py        (D4)
│   ├── rag/
│   │   ├── __init__.py
│   │   ├── retriever.py                 (E3)
│   │   └── reranker.py                  (E4)
│   ├── guardrails/
│   │   ├── sources.py                   (F1)
│   │   └── verify_w2.py                 (F1+F2+F3)
│   ├── observability/
│   │   └── phi_scrubber.py              (F4)
│   └── agents/
│       └── supervisor.py                (G1)
├── rag/
│   ├── __init__.py
│   ├── corpus/
│   │   ├── README.md
│   │   ├── ada/                         (5 chunks)
│   │   ├── usptsf/                      (3 chunks)
│   │   ├── jnc8/                        (3 chunks)
│   │   └── acc-aha/                     (4 chunks)
│   ├── loader.py                        (E2)
│   ├── embedder.py                      (E2)
│   └── index.py                         (E2)
├── sql/
│   ├── extractions_init.sql             (B3)
│   ├── rag_init.sql                     (B3)
│   └── audit_event_types.sql            (B3)
├── eval/
│   ├── rubrics.py                       (C)
│   ├── thresholds.json                  (C)
│   ├── regression_canaries/             (C: 5 cases)
│   ├── extraction/                      (D5: 9 cases)
│   ├── retrieval/                       (E5: 5 cases)
│   ├── verification/                    (F5: 10 cases)
│   ├── end_to_end/                      (G4: 10 cases)
│   └── fixtures/
│       ├── intake-forms/                (4 user-supplied PDFs/PNGs)
│       └── lab-results/                 (4 user-supplied PDFs/PNGs)
└── tests/unit/
    ├── test_schemas_*.py                (4 files, 51 tests)
    ├── test_audit_event_w2_types.py     (B3, 19 tests)
    ├── test_fhir_client_get_binary.py   (B4, 8 tests)
    ├── test_extraction_*.py             (5 files, 81 tests)
    ├── test_attach_and_extract.py       (D4, 8 tests)
    ├── test_rag_*.py                    (4 files, 60 tests)
    ├── test_eval_rubrics.py             (C, 22 tests)
    ├── test_eval_runner.py              (C, 6 tests)
    ├── test_verify_w2.py                (F, 26 tests)
    ├── test_phi_scrubber.py             (F, 29 tests)
    └── test_supervisor.py               (G, 17 tests)
```

### Modified files (Week 1 → Week 2)

- `clinical-copilot/app/audit/models.py` — `EventType` extended with 8 W2 events
- `clinical-copilot/app/tools/fhir_client.py` — `get_binary` method added; shared `_send` helper
- `clinical-copilot/app/extraction/__init__.py` — re-exports for ergonomic imports
- `clinical-copilot/eval/conftest.py` — `rubrics` fixture + session hook
- `clinical-copilot/eval/run_eval.py` — `--w2-rubrics` mode
- `clinical-copilot/pyproject.toml` — added: pgvector, sentence-transformers, Pillow, pypdfium2, rapidocr-onnxruntime
- `clinical-copilot/RAILWAY_DEPLOY.md` — new SQL files + pgvector image note
- `.github/workflows/clinical-copilot.yml` — `w2-rubric-eval` job + last_main artifact handling
- `.gitignore` — `clinical-copilot/eval/.eval_results.json`

---

## Live-mode toggles (env vars)

These switch eval cases from mocked to real-service mode:

| Env var | What it enables | Cost / time |
|---|---|---|
| `COPILOT_EVAL_LIVE_VLM=1` | Real OpenAI vision calls on fixture PDFs (D5 scaffolds) | ~$0.02–$0.05 per case · ~15s each |
| `COPILOT_EVAL_LIVE_RAG=1` | Real Postgres + indexed corpus + embeddings (E5 scaffold) | needs running Postgres + indexed corpus |
| `COPILOT_EVAL_LIVE_SUPERVISOR=1` | Real LLM routing decisions (G4 scaffold) | ~$0.01 per case |
| `COPILOT_TEST_LIVE_RERANKER=1` | Real BGE-reranker-base load + smoke test | one-time ~280MB model download |

Env auto-loaded from `docker/development-easy/.env` by the eval conftest when `COPILOT_EVAL_LIVE_VLM=1`.

---

## Decisions resolved (carried from earlier rounds)

1. **Sample fixture authorship** — user supplied 4 lab + 4 intake PDFs/PNGs in B2. Phase D5 expanded fixture coverage with hand-crafted variants for hallucination + unreadable-scan cases.
2. **Reranker model** — `BAAI/bge-reranker-base` locked.
3. **VLM cost cap per document** — warning-only via `EXTRACTION_HIGH_COST` audit event. `COPILOT_VLM_COST_WARN_USD` defaults to $0.10. Hard cap deferred to cost report.

---

## Out of scope (per architecture §11)

NOT in this build plan:

- ColQwen2 / multi-vector indexing
- Critic agent (W2 spec marks as extension)
- Third document type (referral fax, medication list)
- Lab trend chart widget
- Query rewriting / contextual retrieval
- Portal QuestionnaireResponse intake reader
- DOCX/HTML support beyond Thursday's LibreOffice-via-normalize_to_images path
  (deferred — current normalize.py supports PDF/PNG/JPG/TIFF)
