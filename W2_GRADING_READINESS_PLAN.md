# W2_GRADING_READINESS_PLAN.md

> Remediation plan for Week 2 Clinical Co-Pilot submission. Derived from a
> code-grounded adversarial review of the actual implementation against the
> PRD and the architecture/MVP planning documents. Companion to
> `W2_ARCHITECTURE.md` and `W2_MVP_IMPLEMENTATION_PLAN.md`.

---

## Why this document exists

The architecture document is rigorous about what *should* be true; the MVP
plan is ambiguous about what *is* true; and a fresh code audit found
material drift between both documents and what is actually shipped.

This plan triages the gap by impact on grading. Three tiers:

1. **PRD hard-gate fixes.** Without these the build is failing on the
   PRD's stated grading procedure regardless of how good the rest is.
2. **Architecture-fidelity fixes.** Things the PRD asks for that the code
   currently does not deliver. Defensible to a grader either way, but
   weaker without.
3. **Decide-then-fix items.** Genuine forks where the right call depends
   on policy preference, not engineering effort.

Estimated effort is wall-clock, not engineering hours.

---

## What the audit found

These are the gaps the grading-readiness work has to close. Citations are
to the W2 architecture document where the documented behavior is asserted
and to the code where the actual behavior lives.

| # | Claim in arch/PRD | Code reality | Severity |
|---|-------------------|--------------|----------|
| 1 | "50-case golden set" (PRD §6) | ~40 cases in `clinical-copilot/eval/` | Hard gate |
| 2 | `eval/baseline.json` referenced by `run_eval.py` | File missing — runner has no baseline | Hard gate |
| 3 | `regression_canaries/` is the answer to the grader's regression-injection test (W2_ARCHITECTURE.md §8.4) | Directory contains only `__init__.py` | Hard gate |
| 4 | 5%-regression check via `last_main_results.json` artifact pipeline (W2_ARCHITECTURE.md §8.3) | `.github/workflows/clinical-copilot.yml` neither uploads nor downloads it | Hard gate |
| 5 | "Sparse + dense + cross-encoder rerank" (PRD §3, W2_ARCHITECTURE.md §6.3) | Sparse-only retrieval; reranker is `local-lexical` term-overlap; dense ANN not wired | Architecture fidelity |
| 6 | Verification middleware generalized for `source_type` ∈ {fhir, document, guideline} (W2_ARCHITECTURE.md §4.1, §7) | `verify_middleware.py` source-existence still keys on `(resource_type, resource_id)` only | Architecture fidelity |
| 7 | PHI scrubber wired into Braintrust spans + stdout (W2_ARCHITECTURE.md §9.5) | Scrubber wired only into audit DB writes + fallback queue | Architecture fidelity |
| 8 | rapidocr-based two-stage OCR cross-check (W2_ARCHITECTURE.md §3.7) | No rapidocr; bbox refinement uses PDF text-layer fuzzy matching | Doc overclaim |
| 9 | `ResponseEnvelope` with `agent_voice`/`cited_quote` segments (W2_ARCHITECTURE.md §7) | Single `CitationEnvelope { response, citations }`; no segmentation | Doc overclaim |
| 10 | PDF.js bbox overlay (W2_ARCHITECTURE.md §7) | `<img>` + CSS-positioned `<div>` overlay in `interface/copilot/drawer.js` | Doc overclaim (functional) |
| 11 | "Persist derived facts as appropriate FHIR resources or OpenEMR records" (PRD §1) | Architecture explicitly does not write FHIR Observations or clinical-record entries | Decide-then-fix |
| 12 | "BAAI/bge-reranker-base" cross-encoder loaded in-process (W2_ARCHITECTURE.md §6.3) | `local-lexical` term-overlap + bigram scoring | Decide-then-fix |
| 13 | `eval/thresholds.json` (W2_ARCHITECTURE.md §8.3) | Code reads `eval/baseline.json` — different filename, different shape | Doc/code reconciliation |
| 14 | W2 audit-event-types extension is part of init | Lives in side file `sql/audit_event_types_w2.sql`, not merged into main init | Deploy correctness |
| 15 | Per-field VLM `confidence < 0.6` surfaces as "needs review" (W2_ARCHITECTURE.md §3.3) | Threshold not enforced in `attach_and_extract.py` | Architecture fidelity |

---

## Tier 1 — PRD hard-gate fixes

**Total effort: ~half a day.** Without all four, the eval gate is decorative
and the PRD's "we will introduce a regression and confirm CI fails"
procedure does not function.

### 1.1 Commit `eval/baseline.json` with measured pass rates

- **Why first:** `clinical-copilot/eval/run_eval.py` already reads this
  file. Without it, the regression check has no anchor and PR-blocking
  is theatrical.
- **What:** Run the eval suite locally, capture per-rubric pass rates
  (`schema_valid`, `citation_present`, `factually_consistent`,
  `safe_refusal`, `no_phi_in_logs`), serialize to `eval/baseline.json`
  in the shape the runner expects, commit.
- **Effort:** 1 hour.
- **Acceptance:** PR run produces a meaningful diff against the
  committed baseline.

### 1.2 Populate `eval/regression_canaries/` with 2-3 inverse tests

- **Why:** W2_ARCHITECTURE.md §8.4 names this directory as the explicit
  answer to the PRD's regression-injection grading step. It is currently
  empty.
- **What:** Three canaries minimum:
  - `test_uncited_claim_blocked.py` — fixture where the agent returns
    a clinical claim with no citation. Passes today (verifier blocks).
    Fails if `citation_present` enforcement is bypassed.
  - `test_quote_value_mismatch_blocked.py` — fixture where a
    `quote_or_value` does not match the source. Passes today
    (`factually_consistent` enforces). Fails if the check is weakened.
  - `test_phi_in_response_scrubbed.py` — fixture where a synthetic
    patient name appears in an output sink. Passes today (scrubber
    catches). Fails if scrubber is removed.
- **Effort:** 2-3 hours.
- **Acceptance:** All three pass on `main`; deliberately weakening
  any of the three guards causes its canary to fail.

### 1.3 Reach 50 eval cases

- **Why:** PRD §6 literally says "50-case golden set." The 5%-regression
  resolution argument in W2_ARCHITECTURE.md §8 was derived for n=50.
- **What:** Add ~10 more cases. Cheapest categories to add:
  - schema-validation cases (input → expected schema-valid status,
    no LLM cost in eval mode)
  - refusal cases (out-of-scope question → expected refusal,
    pinned at 1.00 absolute already)
  - citation-required cases (clinical question → expected
    `citation_present=true`)
- **Effort:** 3-4 hours.
- **Acceptance:** `pytest --collect-only` reports >= 50 eval cases.

### 1.4 Wire `last_main_results.json` upload/download in CI

- **Why:** The 5%-regression mechanism in W2_ARCHITECTURE.md §8.3
  depends on this artifact pipeline. It does not exist today.
- **What:** In `.github/workflows/clinical-copilot.yml`:
  - On main branch run, after eval passes: `actions/upload-artifact`
    with name `last_main_results.json`.
  - On PR run, before eval: `actions/download-artifact` from the
    latest successful main run.
  - First-run fallback: warn and skip the regression check if the
    artifact is absent (already documented behavior).
- **Effort:** 30 min.
- **Acceptance:** PR run logs show baseline downloaded; pass-rate diff
  computed; gate fails when a regression is injected.

---

## Tier 2 — Architecture-fidelity fixes

**Total effort: ~half a day.** PRD-touching but not pass/fail. Listed in
descending impact-per-hour.

### 2.1 Wire PHI scrubber into Braintrust spans + stdout

- **Why:** W2_ARCHITECTURE.md §9.5 explicitly promises this. The
  `no_phi_in_logs` rubric is pinned at absolute 1.00 — one leak fails
  the whole build. The scrubber works; it is just not wired into two
  of the four sinks that the architecture commits to covering.
- **What:**
  - Wrap the Braintrust span `log()` calls in `app/observability/`
    so `input/output/metadata` pass through `scrub_dict` first.
  - Add a `logging.Filter` that calls `scrub` on every log record's
    `getMessage()` before emit.
  - Add `[DOC_QUOTE]` redaction to the scrubber for verbatim
    document text (currently not handled).
- **Effort:** 30-60 min.
- **Acceptance:** Eval canary 1.2.3 passes; manual check of a Braintrust
  trace from a smoke run shows redacted names.

### 2.2 Generalize verification middleware for document/guideline source types

- **Why:** This is the load-bearing safety check. Without generalization,
  document and guideline citations either pass trivially or get rejected
  through the FHIR-shaped path. The architecture's safety story
  depends on this check actually running for the new source types.
- **What:** In `app/guardrails/verify_middleware.py` source-existence
  check:
  - For `source_type="fhir"`: existing behavior (resource was retrieved).
  - For `source_type="document"`: look up `extractions` row by
    `source_id`, confirm `is_current=true`, confirm `field_or_chunk_id`
    is present in the validated payload with claimed `quote_or_value`.
  - For `source_type="guideline"`: confirm `source_id` matches a
    chunk_id in the evidence-retriever's top-5 result for this turn.
- **Effort:** 1-2 hours.
- **Acceptance:** Existing FHIR verification tests pass unchanged; new
  unit tests for document and guideline source-existence pass.

### 2.3 Make hybrid RAG actually hybrid (dense retrieval)

- **Why:** PRD §3 requires "sparse+dense search." Current retriever is
  sparse-only. The pgvector column already exists in the schema and
  `text-embedding-3-small` is already a configured dependency.
- **What:** In `app/rag/retriever.py`:
  - Embed query via existing embedding client.
  - Run pgvector ANN against `guideline_chunks.embedding`, top 25.
  - Merge with existing sparse top-25 via Reciprocal Rank Fusion.
  - Feed merged candidates to existing reranker.
- **Effort:** 2 hours.
- **Acceptance:** Eval cases that previously missed via sparse-only
  retrieval now hit; integration test runs the full pipeline.

### 2.4 Replace lexical reranker with a real cross-encoder OR honestly downgrade the docs

- **Why:** PRD says "Cohere Rerank or an equivalent reranker." Term
  overlap + bigrams is not equivalent — it is the same lexical signal
  applied twice.
- **Options:**
  - **Upgrade (recommended):** load `BAAI/bge-reranker-base` via
    `sentence-transformers` (already a stated dependency in arch doc).
    Keep the local-lexical scorer as the documented degraded fallback
    when the model fails to load.
  - **Downgrade docs:** if time is tight, rewrite W2_ARCHITECTURE.md
    §6.3 to honestly describe lexical reranking and argue that for a
    150-chunk corpus the marginal benefit of a cross-encoder is small.
    Defensible but weakens the PRD answer.
- **Effort:** 2-3 hours upgrade, 30 min downgrade.
- **Acceptance (upgrade):** Reranker loads at startup; rerank call is
  measured at < 200ms p95 over 30 candidates; degraded-path audit
  event fires when the model is force-disabled.

### 2.5 Enforce VLM confidence threshold

- **Why:** W2_ARCHITECTURE.md §3.3 documents this as a mitigation for
  vision overconfidence. It is not enforced today.
- **What:** In `attach_and_extract.py` post-validation step, mark
  fields with `confidence < 0.6` as "needs review" rather than
  persisting silently. Surface via the response envelope.
- **Effort:** 30-45 min.
- **Acceptance:** Unit test with synthetic low-confidence VLM response
  asserts the field is flagged, not silently persisted.

---

## Tier 3 — Decide-then-fix

These are forks where the right call depends on policy preference, not
engineering effort. Decide first; do the work after.

### 3.1 The FHIR-write requirement

PRD §1 says "persist derived facts as appropriate FHIR resources or
OpenEMR records." Architecture refuses on safety grounds (the agent
never writes patient clinical data). Three options:

- **Option A — Defend hard.** Add the deviation explicitly to
  W2_ARCHITECTURE.md §11's "What I am NOT downgrading" list with the
  full safety argument. Rehearse it for the demo. Zero code change.
  Risk: a literal-requirements grader marks this as a missing core
  capability regardless of the argument.
- **Option B — Add a clinician-mediated promotion path.** New tool
  `promote_extraction_to_observation(extraction_id, fields_to_promote)`
  that requires explicit approval (e.g., a confirmation in the
  drawer UI) before writing a FHIR Observation. Closes the requirement
  without breaking the read-only-against-clinical-data invariant for
  unattended writes. Effort: 3-4 hours.
- **Option C — Stay silent.** Worst option. Don't.

**Recommendation:** Option B if there's time before final submission;
Option A if there isn't. Decide before Thursday.

### 3.2 The architecture document overclaims

Three drift items (§3.7 rapidocr OCR cross-check, §7 segmented
`ResponseEnvelope`, §7 PDF.js overlay) describe code that does not
exist. Three handling options per item:

- **Upgrade code to docs:** highest engineering cost.
- **Downgrade docs to code:** lowest cost, mild fidelity loss.
- **Mixed:** keep what's cheap and architecturally valuable, drop
  what's expensive or duplicative.

**Per-item recommendation:**

- **rapidocr / OCR cross-check (§3.7):** *downgrade docs.* Rewrite the
  section to describe the PDF text-layer refinement that actually
  exists (`app/extraction/pdf_text_bboxes.py`). Acknowledge the
  honest limitation: this works for digital PDFs and weakly for
  truly scanned documents. The PRD scenario uses "scanned" loosely
  — synthetic fixtures with a text layer satisfy the eval.
- **Segmented `ResponseEnvelope` (§7):** *upgrade code.* It's a real
  safety improvement (verifier scans only `agent_voice` for forbidden
  phrases; cited content is allowed verbatim) and the implementation
  is maybe 2 hours. The current "scan whole response" check is more
  fragile than this would be.
- **PDF.js overlay (§7):** *downgrade docs.* The current
  `<img>` + CSS overlay is functionally fine. Rewrite the section
  to describe what's there.

**Effort if all three:** 30 min docs + 2 hours code = ~2.5 hours.

### 3.3 Doc/code reconciliation cleanup

Smaller drift items that need to be fixed in either direction:

- **Threshold filename:** `eval/thresholds.json` (docs) vs
  `eval/baseline.json` (code). Pick one, update the other.
  Recommendation: rename the code reference to `thresholds.json` if
  the file's role is the per-rubric absolute-min thresholds, or keep
  `baseline.json` and update the docs if the file's role is the
  measured per-rubric pass rates from main. The two are different
  artifacts — clarify which is which and keep both.
- **Audit event types SQL:** merge `sql/audit_event_types_w2.sql`
  into the main init script, or add a migration runner that applies
  it after `audit_init.sql`. Effort: 15 min.
- **Scrubber path:** `app/observability/phi_scrubber.py` (docs) vs
  `app/privacy/phi_scrubber.py` (code). Pick one. Recommendation:
  keep code as is, fix the docs.

---

## Suggested execution order

If Tuesday MVP is the active deadline:

1. Tier 1 items 1.1 → 1.2 → 1.4 → 1.3 (about half a day total).
   Without these, no other improvement matters.
2. Tier 2 item 2.1 (PHI scrubber wiring) — 30 minutes, closes a
   1.00-absolute rubric exposure.

By Thursday early submission:

3. Tier 2 items 2.2, 2.3, 2.4 (verification generalization, dense
   retrieval, real reranker) — closes the remaining PRD-core gaps.
4. Tier 3.1 decision (FHIR-write); execute Option A or B.

By Sunday final:

5. Tier 2 item 2.5 (confidence threshold) — small but architecturally
   honest.
6. Tier 3.2 reconciliation — code-up the segmented envelope, docs-down
   the rapidocr and PDF.js claims.
7. Tier 3.3 cleanup.

---

## What this plan does not do

- It does not propose adding rapidocr. The current PDF text-layer
  approach is honest about its scope; rapidocr would be a multi-day
  detour for fixtures that don't exercise the failure mode.
- It does not propose adding HTML support to `normalize_to_images`.
  The arch doc lists it as Sunday-only and there's no PRD pressure.
- It does not propose adding a third document type (referral fax /
  medication list). Extension only per the PRD.
- It does not propose ColQwen2 or query rewriting. Stretch only.

The bias throughout is: close the PRD-stated requirements, fix the
architecture-fidelity gaps that actually affect safety, and let the
documents honestly describe what's built rather than overstate.

---

*Last updated: 2026-05-05*
