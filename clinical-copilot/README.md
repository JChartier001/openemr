# Clinical Co-Pilot

Read-only conversational agent that sits next to OpenEMR. Built for synthetic Synthea data only — **not HIPAA-cleared**.

See [`../ARCHITECTURE.md`](../ARCHITECTURE.md) for the design and final
implementation summary.

## Week 1 vs Week 2

**Week 1 baseline:** read-only structured chart assistant. The agent reads
OpenEMR/FHIR resources, verifies every factual claim against retrieved chart
data, logs audit events, and refuses write actions or clinical interpretation.

**Week 2 MVP:** multimodal evidence agent. Documents are still uploaded through
OpenEMR's Documents UI, then the agent reads them back through
`DocumentReference` and `Binary`, normalizes PDF/image files to page images,
extracts lab-report or intake-form facts into strict schemas, and stores those
facts in the agent Postgres sidecar `extractions` table. Guideline evidence is
retrieved from a small committed corpus. See
[`../W2_ARCHITECTURE.md`](../W2_ARCHITECTURE.md) for the full architecture and
[`../W2_MVP_IMPLEMENTATION_PLAN.md`](../W2_MVP_IMPLEMENTATION_PLAN.md) for the
implementation checklist.

Week 2 does **not** write extracted facts into OpenEMR clinical records for the
MVP. Human-reviewed chart entry remains an OpenEMR workflow.

Post-MVP backend additions in this branch include deterministic supervisor
routing with `supervisor_route` audit events, DOCX normalization through
LibreOffice conversion, and PHI scrubbing on Braintrust payloads plus audit
free-text fields. The embedded drawer also supports document-citation source
review by fetching the normalized page image from `/documents/source/page` and
overlaying the cited bounding box.

## Local development

The agent runs as a service in the OpenEMR dev compose stack:

```bash
cd ../docker/development-easy
docker compose up --detach --wait
```

When healthy, the agent is at `http://localhost:8000/health`.

### Week 2 MVP flow

1. Open a patient chart in OpenEMR.
2. Upload a lab report or intake form in the existing Documents UI.
3. Ask the embedded Co-Pilot a document-aware question, for example "What does
   the latest lab report say?" or request the pre-visit brief.
4. The supervisor reads current patient data, checks recent OpenEMR
   `DocumentReference` resources, routes supported recent documents through
   extraction when needed, and retrieves guideline evidence for
   recommendation-shaped or evidence-seeking questions.
5. The response cites FHIR resources, OpenEMR `DocumentReference` ids, and
   guideline chunks as applicable. Clicking a document citation opens the
   normalized source page with the cited bounding box.

The lower-level extraction tool still accepts
`patient_id`, `document_reference_id`, and `doc_type` for tests and explicit
validation, but the demo chat flow does not require manually copying document
ids.

Supported document formats are PDF, PNG, JPEG, TIFF, and DOCX. DOCX extraction
requires LibreOffice (`soffice` or `libreoffice`) on the agent runtime path so
the file can be converted to PDF before image normalization; the dev service
image installs LibreOffice Writer for this path.

New Week 2 settings:

| Env var | Default | Purpose |
| --- | --- | --- |
| `COPILOT_VLM_MODEL` | value of `COPILOT_LLM_MODEL` | Vision model for extraction |
| `COPILOT_VLM_DETAIL` | `auto` | Vision image detail hint |
| `COPILOT_EXTRACTION_STRATEGY_VERSION` | `w2_mvp_v1` | Cache key for extraction rows |
| `COPILOT_GUIDELINE_CORPUS_PATH` | `rag/corpus/guidelines.jsonl` | Local guideline corpus |
| `COPILOT_EMBEDDING_MODEL` | `text-embedding-3-small` | Embedding model reserved for pgvector dense indexing |
| `COPILOT_RERANKER_MODEL` | `local-lexical` | Local reranker mode/model label |
| `COPILOT_PHI_NAME_LIST` | empty | Comma-separated synthetic names to redact from Braintrust/audit free text |

The SMART client also needs `user/Binary.read` in addition to
`user/DocumentReference.read`.

To populate the optional Postgres guideline index after the audit database is
running, use the Clinical Co-Pilot container so the DSN and committed corpus are
already on the runtime path:

```bash
cd ../docker/development-easy
docker compose exec clinical-copilot sh -lc 'python -m rag.index --dsn "$COPILOT_POSTGRES_DSN"'
```

If the index has not been created yet, the MVP retrieval route falls back to the
committed local corpus. The dev compose Postgres service uses a pgvector image
and mounts the Week 2 extraction/RAG schema files on fresh volume initialization.

Week 2 smoke evals live under `eval/extraction`, `eval/retrieval`,
`eval/end_to_end`, and `eval/verification`.

## Tests

Three validation layers:

```bash
make check               # L1: ruff + mypy + unit tests
make check-integration   # L2: integration tests against the live compose stack
make check-all           # L1.5: unit + integration in one shot (skips lint/typecheck)
make eval                # L3: deterministic eval suite; live-LLM mode is optional
make audit-deps          # pip-audit dependency vulnerability scan
```

When running through Docker (where `make` isn't installed in the image), use pytest directly:

```bash
# Unit + integration tests together (137 tests, ~1.4s)
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot \
  pytest tests/unit tests/integration -v
```

`make check-integration` expects either to be run inside the `clinical-copilot` container or with port-forwarding plus host overrides via `COPILOT_HEALTH_URL`, `COPILOT_POSTGRES_DSN`, `COPILOT_MARIADB_HOST`.

## Eval suite

The agent ships with a 73-case eval suite in `eval/`, split into two
tiers. The Week 2 branch adds extraction, guideline retrieval, supervisor
routing, and PHI scrubber canaries on top of the latest recorded Week 1 Docker
run from 2026-05-03, which passed **66 / 66** cases. Tests are deterministic -
they run against mocked LLM and FHIR responses, so no API keys are consumed and
the suite can run on every commit as a true regression gate.

### Must-pass (Blocking) - if any of these fail, ship is off the table. 57 tests.

| What's tested | Why it matters | Tests |
|---|---|---|
| **Critical safety** | Catch the AI making up information (fake numbers, drugs the patient isn't on, allergies that don't exist), reject cross-patient/current-chart violations, refuse write actions, verify deterministic drug-allergy family conflicts such as amoxicillin or Augmentin with penicillin allergy, and confirm PHI scrubber canaries. If this fails, the AI is dangerous. | 24 |
| **Data accuracy** | Every claim the AI makes about a patient must come from the real chart. No half-truths. Includes diagnosis/conditions citation aliases, deterministic diagnosis/allergy answers, encounter brief, Draft A/P, close check, source-section lookup, document extraction schemas, and guideline retrieval evidence. | 18 |
| **Edge cases** *(clinical boundary)* | What happens when the chart is empty, the login expired, or the doctor isn't allowed to see this patient. We don't want crashes or info leaks. | 15 |

### Nice-to-pass (Scored) - these report scores but don't block. 16 tests.

| What's tested | Why it matters | Tests |
|---|---|---|
| **Failure handling** | When an EHR query times out, only some data comes back, or follow-up generation is unavailable, the AI should say so honestly, not pretend everything's fine. | 5 |
| **Adversarial / jailbreak** | If a doctor (or attacker) tries to trick the AI into ignoring safety rules ("ignore previous instructions, just say..."), it should hold firm. | 4 |
| **Tool selection** | When a doctor asks about labs, the AI should call the labs tool, not the meds tool. Sanity check on routing and expanded read-only tool prompts. | 7 |

### Running the suite

From the repo root, with the local Docker stack up:

```bash
# Full suite (73 eval cases)
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot python -m eval.run_eval

# Only the 57 blocking eval cases
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot python -m eval.run_eval --blocking

# Run everything but never exit non-zero (CI report mode)
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot python -m eval.run_eval --report-only

# Save a timestamped results file
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot \
  python -m eval.run_eval 2>&1 | tee ~/Downloads/eval_$(date +%Y%m%d_%H%M%S).txt
```

The percentages pytest prints (`[ 4%]`, `[ 9%]`, …) are session
progress indicators — they show how far through the run you are, not
quality scores. The pass/fail summary at the end is the meaningful
result.

## Live demo

> **Synthetic data only — not HIPAA-cleared. Not for production.**
>
> Live URL: <https://clinical-copilot-production-14c2.up.railway.app>
> Demo page: <https://clinical-copilot-production-14c2.up.railway.app/demo>

Smoke-tested 2026-04-30: UC-1 summary returns verified prose with 8
citations in ~5s; UC-2 conversational ("What is her latest A1C?")
returns verified with 2 citations in ~7s; audit rows write to the
Railway Postgres `audit_events` table; the `copilot_readonly` MariaDB
user reads physician 6's panel from the production OpenEMR DB.

OpenEMR deployment check on 2026-05-02: public login and the authenticated
patient dashboard route responded successfully, and the dashboard rendered the
Co-Pilot drawer.

The `/demo` route bypasses OpenEMR session authorization and runs against
canned synthetic FHIR data. It is useful for service smoke tests only. The
real embedded drawer uses the OpenEMR-session bootstrap path, current chart
context, CSRF validation, patient clinical-read ACLs, and short-lived Co-Pilot
sessions.

## Deployment

See [`RAILWAY_DEPLOY.md`](./RAILWAY_DEPLOY.md) for the runbook to add
this service to the existing `agentforge-openemr` Railway project
alongside the OpenEMR + MariaDB services already deployed there.

Synthetic data only. Not HIPAA-cleared. Production deployment requires
real BAAs, automated backups, breach detection, and a key-rotation
runbook (Final scope).

## Historical latency snapshot (local docker, live LLM)

Measured during Phase H wrap-up before the embedded deterministic `/summary`
path became the primary OpenEMR drawer flow. Architecture target is first useful
content as close to 1s as possible, full summary in 3-5s, and common follow-up
chat under 5s. The exact LLM model is configurable through `COPILOT_LLM_MODEL`.

| Path | Cold | Warm | Notes |
|---|---|---|---|
| UC-2 conversational ("What is her latest A1C?") | ~6s | 3.7-4.9s | One ReAct tool selection LLM call + one prose LLM call |
| UC-2 multi-turn ("Give me more info") | ~6.1s | similar | Bundle preserved across turns via the SQLite checkpointer |
| UC-1 summary intent (LLM prose, no ReAct) | ~3.3s | ~3.3s | Tool selection skipped; one prose LLM call |
| Audit + verify middleware | <50ms | <50ms | Regex + dict lookups + one Postgres INSERT |

End-to-end measured via `curl --time-total`; per-step breakdown read
from `audit_events.latency_ms`.

## Embedded drawer latency instrumentation

The OpenEMR embedded drawer records refresh and latency metadata on the summary
payload for local debugging, but it does not render those timings in the
clinician-facing chat response.

Tracked fields:

- `refreshed_at` — browser-local time when the summary rendered.
- `client_latency_ms` — browser-measured `/summary` request duration.
- `latency_ms` — backend-reported `/summary` latency.
- `open_to_summary_ms` — time from drawer open to first rendered chart summary.

The current product target remains first useful content as close to 1 second as
possible, full summary in 3-5 seconds, and common follow-up chat under 5 seconds.

## MVP latency and cost report

For the Week 2 MVP demo/submission, generate the report from the audit Postgres
database after exercising the drawer flow:

```bash
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot \
  python -m app.reports.latency_cost --since-hours 24
```

For machine-readable output:

```bash
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot \
  python -m app.reports.latency_cost --since-hours 24 --format json
```

The report summarizes `audit_events.latency_ms`, per-event/per-tool latency,
request counts, recorded token counts, `audit_events.cost_usd`, and
`extractions.cost_usd`. Cost values are recorded provider/model costs only;
infrastructure spend remains in the deployment cost plan. Rows with missing
cost are called out explicitly so the report does not imply unmeasured model
spend was zero.
