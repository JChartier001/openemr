# BUILD_PLAN.md — Clinical Co-Pilot, Early Submission

## Status (2026-04-28)

| Phase | Status | Commit | Tests |
|-------|--------|--------|-------|
| A — Foundation | ✅ Committed | `5f2a5e7f2` | 1 unit + 3 integration |
| B — Identity & authorization | ✅ Committed | `41c0b39c4` | 21 unit + 12 integration |
| C — Audit & observability | ✅ Committed | `2bb98e1df` | 33 unit + 14 integration |
| D — FHIR client + 7 tools | ✅ Committed | `49fbe9b42` | 44 unit + 16 integration |
| E — LangGraph agent + verification | ✅ Committed | `029e220a3` | 58 unit + 16 integration |
| F — Initial eval suite | 🚧 WIP — committed as scaffold | (next) | 1 of 7 eval cases passing |
| G — Railway deploy | ⏳ Pending | — | — |

**Where to resume tomorrow:** see "Resuming Tomorrow" at the bottom of this file.

## Context

`ARCHITECTURE.md`, `USERS.md`, and `AUDIT.md` describe a planned read-only conversational agent that sits next to OpenEMR and gives a primary care physician fast chart context in the 60–90 seconds between patient rooms. The architecture is consistent across all three docs, but **none of it is built yet**: there is no `clinical-copilot/` directory, no Python code, no Postgres service in `docker/development-easy/docker-compose.yml`, and no `copilot_readonly` MariaDB user. CI is PHP-only.

This plan covers the **Thursday Early Submission scope** from `ARCHITECTURE.md` §15: FastAPI agent service, core FHIR + DB tools, two-source authorization, verification middleware, Postgres audit DB with encrypted fallback queue, Braintrust observability, an initial eval suite, and Railway deployment to a synthetic-data-only environment. Final-scope items (UC-1 pre-visit summary, remaining tools, expanded evals, cost analysis, regression gating) are explicitly out of scope.

The build is sequenced so every phase is independently shippable, every line of new code is gated by a three-layer test suite (unit on commit, integration on PR, LLM eval on PR to `main`), and the load-bearing correctness properties (authorization, audit, verification) are spelled out concretely enough to implement without re-reading the architecture doc.

---

## Glossary & Identifier Model

These terms appear throughout the plan. Defined once here so they aren't ambiguous downstream.

- **`physician_id`** — OpenEMR `users.id`, integer. The canonical key used for `patient_data.providerID` and `openemr_postcalendar_events.pc_aid` comparisons.
- **`practitioner_uuid`** — `users.uuid`, the FHIR Practitioner UUID returned in the OAuth `fhirUser` claim.
- **`pid`** — OpenEMR `patient_data.pid`, integer. Used in SQL only.
- **`patient_uuid`** — `patient_data.uuid`. **This is what FHIR uses as `Patient.id`**, not `pid`. All FHIR queries use `patient_uuid`. The translation `pid ↔ patient_uuid` happens at the tool boundary against the read-only DB.
- **Session** — a tuple of `(physician_id, calendar_date_in_openemr_timezone)`. Sessions are scoped per physician; cache keys always include `physician_id`. A session ends at midnight in OpenEMR's configured timezone or when the OAuth token expires.
- **OpenEMR timezone** — read once at process start from OpenEMR's configured `gbl_time_zone` (or the `TZ` env var the dev stack injects into MariaDB). All "today" comparisons use this timezone, **not** the MariaDB server clock and **not** UTC. Concretely: queries use `CONVERT_TZ(NOW(), @@session.time_zone, :openemr_tz)` rather than `CURDATE()`.

---

## Build Phases

Each phase ends with green CI for the jobs that exist at that point (see "Per-Phase CI Expectations" below). Don't start phase N+1 until phase N's tests pass.

### Phase A — Infrastructure Foundation

This is significant infrastructure work — Docker Compose changes, two databases, SQL grants, CI, pre-commit, Python tooling — not just scaffolding. Treat it accordingly.

- **A.1 — `clinical-copilot/` skeleton.** Directory tree from `ARCHITECTURE.md` §2. FastAPI with `/health` returning `{"status": "ok", "version": <git sha>}`. `pyproject.toml` with `uv` for lockfile reproducibility. Pin every dependency.
- **A.2 — Docker Compose.** Add to `docker/development-easy/docker-compose.yml`:
  - `clinical-copilot` (builds from `../../clinical-copilot/Dockerfile`, depends on `mysql` and `postgres` healthy, `TZ` env from OpenEMR config)
  - `postgres` (Postgres 16, named volume, schema initialized via `/docker-entrypoint-initdb.d/`)
  - `copilot-db-init` (one-shot `mariadb` client container that runs `sql/copilot_readonly.sql` after `mysql` is healthy; idempotent — uses `CREATE USER IF NOT EXISTS`, `GRANT` is idempotent already; safe on repeated `docker compose up`)
- **A.3 — SQL artifacts (idempotent).**
  - `sql/copilot_readonly.sql`: `CREATE USER IF NOT EXISTS 'copilot_readonly'@'%' IDENTIFIED BY :pwd;` then column-scoped `GRANT SELECT (id, uuid, username, active) ON openemr.users TO 'copilot_readonly'@'%';` (and the equivalent for `patient_data` and `openemr_postcalendar_events` columns from `ARCHITECTURE.md` §3). Password sourced from a Docker secret / `.env`. `FLUSH PRIVILEGES` at the end.
  - `sql/audit_init.sql`: full schema (see "Audit Schema" below). Idempotent via `CREATE TABLE IF NOT EXISTS` and `CREATE INDEX IF NOT EXISTS`.
- **A.4 — Python quality stack.** `ruff` (lint + format), `mypy --strict`, `pytest` + `pytest-asyncio`, `pip-audit` for dependency vulnerability scanning. Single command `make check` runs lint + type + unit. `make audit-deps` runs `pip-audit`.
- **A.5 — CI workflow.** New `.github/workflows/clinical-copilot.yml` with three jobs (see "CI Matrix" below). Job-level guards skip jobs cleanly when their prerequisites don't yet exist.
- **A.6 — Pre-commit hooks.** Extend `.pre-commit-config.yaml` with `ruff format`, `ruff check`, `mypy` scoped to `clinical-copilot/`.

**Test deliverable:** unit test asserts `/health` returns 200; integration test asserts `docker compose up` brings all services to healthy and the `copilot-db-init` job succeeds twice in a row (idempotency check).

### Phase B — Identity & Authorization

The hardest correctness surface. Build it first; everything else depends on it.

- **B.1 — OAuth2 token validation.** `app/auth/oauth.py` validates the SMART token against OpenEMR's `/oauth2/default/introspect` endpoint. Required claims:
  - `active=true`
  - `iss` matches the configured `OPENEMR_OAUTH_ISSUER`
  - `aud` includes the configured `COPILOT_OAUTH_AUDIENCE`
  - `exp` not in the past (clock skew tolerance: 60s)
  - `scope` contains every scope from `ARCHITECTURE.md` §4 (`user/Patient.read`, `user/Observation.read`, `user/MedicationRequest.read`, `user/AllergyIntolerance.read`, `user/Condition.read`, `user/Encounter.read`, `user/DocumentReference.read`, `openid`, `fhirUser`)
  - `fhirUser` present and matches `Practitioner/{uuid}` shape
  Reject with 401 on any failure. The chat does not maintain a separate login; OpenEMR is the IdP per `ARCHITECTURE.md` §4.
- **B.2 — Read-only MariaDB client.** `app/db/readonly.py` using `aiomysql`. Connection pool sized to FastAPI worker count. **Parameterized queries only.** DSN points at `copilot_readonly` from A.3. Sessions explicitly set `time_zone` to the OpenEMR timezone at connection acquire time.
- **B.3 — Identity resolver.** `app/auth/identity.py`: `practitioner_uuid → physician_id` via `SELECT id FROM users WHERE uuid = :uuid AND active = 1`. If the user is inactive or the UUID is unknown, reject with 403 (not 401 — the token was valid, the principal isn't authorized). Result cached **keyed on `practitioner_uuid` only**, TTL 5 min, invalidated on token refresh. Cache is a per-process `TTLCache`; never shared across physicians because the key includes the UUID.
- **B.4 — Two-source authorization.** `app/auth/authorize.py`:
  - Source A: `SELECT pid FROM patient_data WHERE providerID = :physician_id`
  - Source B: `SELECT pc_pid FROM openemr_postcalendar_events WHERE pc_aid = :physician_id AND DATE(CONVERT_TZ(pc_eventDate, @@session.time_zone, :openemr_tz)) = DATE(CONVERT_TZ(NOW(), @@session.time_zone, :openemr_tz))`
  - `is_authorized(physician_id, pid_or_uuid) -> bool` checks the union. Cache scoped per `(physician_id, calendar_date_in_openemr_tz)`; explicit invalidation at OpenEMR-timezone midnight. Cache miss → re-query both sources before denying.
  - Authorization accepts either `pid` or `patient_uuid`; the function resolves the UUID to `pid` against the read-only DB before checking.
- **B.5 — FastAPI auth dependency.** Injects `(physician_id, is_authorized)` into every protected route. Token validation, identity resolution, and session creation happen in this dependency before any business logic runs.

**Known limitations (mirrored from `ARCHITECTURE.md` §4, deferred to Final or beyond):**
- No facility / multi-tenant scoping. Single-facility assumption.
- No support for substitute providers, care teams, shared panels beyond same-day schedule coverage.
- No pre-appointment chart review for tomorrow's patients.
- Deleted patients (`patient_data.deleted = 1`, where present) are not filtered out — the plan assumes Synthea data has no soft-deletes; production hardening is Final-scope.
- Recurring appointments resolve by `pc_eventDate` only; recurrence series expansion is Final-scope.

**Test deliverable:** unit tests for `is_authorized` (mocked DB) covering both sources, cache hit/miss, timezone-boundary midnight; integration tests against Synthea — physician sees their panel, sees today's scheduled patients, denied for patients on neither list, denied across timezone midnight if appointment date doesn't match OpenEMR's "today".

### Phase C — Audit & Observability

The compliance system of record. Audit writes are interleaved with tool calls — not deferred to a final log node — so the trail survives mid-graph crashes.

- **C.1 — Postgres audit client.** `app/audit/postgres.py` using `asyncpg`. Schema is defined in this plan (see "Audit Schema" below).
- **C.2 — Audit event model.** `app/audit/models.py` — frozen `AuditEvent` dataclass mirroring the Postgres schema 1:1. Verification status is an enum: `verified | unable_to_verify | conflicting | blocked | not_applicable`.
- **C.3 — Encrypted fallback queue.** `app/audit/fallback.py` — local SQLite at `/var/lib/copilot/fallback.db`. **Fernet encrypts the event payload (a single JSONB-equivalent column), not the SQLite file.** The schema is:
  - `id INTEGER PRIMARY KEY` (plaintext, used for ordering)
  - `enqueued_at TIMESTAMP` (plaintext, used for replay ordering and queue-depth metrics)
  - `payload BLOB` (Fernet ciphertext of the full `AuditEvent` JSON, including `physician_id`, `patient_uuid`, query, tool calls, response, etc.)
  - `replay_attempts INT` (plaintext)
  - The Fernet key is sourced from the `FALLBACK_QUEUE_KEY` env var; rotation is documented but out of scope for Early Submission.
  `replay()` decrypts and drains in `enqueued_at` order on next successful Postgres write. SQLite file is `chmod 0600` and on a volume not exposed outside the container.
- **C.4 — `AuditLogger`.** Three-tier behavior:
  1. Write to Postgres. Success → done.
  2. On Postgres failure, write to fallback. Success → return; replay attempted on next request.
  3. On both failures, raise `AuditWriteFailure`. The request handler returns 503 with body `{"error": "audit_unavailable"}` — no PHI in the message, no PHI in the log line.
  Audit writes happen **at three points** in the request lifecycle:
  - `request_started` — after auth resolves; one event per request.
  - `tool_call` — one event per tool invocation, regardless of whether subsequent steps succeed.
  - `request_completed` — one event with verification status, latency, token count, cost. If generation crashes, a `request_failed` event is written instead with the failure reason and the prior tool-call events stand.
- **C.5 — PHI minimization in audit.** What gets logged:
  - Logged: `physician_id`, `patient_uuid`, query text, tool name, FHIR resource type, FHIR resource IDs returned, count of resources, latency, token counts, cost, verification status, response text (already shown to the physician).
  - Not logged: raw FHIR resource bodies, free-text DocumentReference content, OAuth bearer tokens, MariaDB row contents beyond IDs.
  - Encryption-at-rest: Postgres relies on Railway volume-layer AES-256 (matches OpenEMR's posture per `AUDIT.md` §5.4). Fallback payloads are Fernet-encrypted.
- **C.6 — Braintrust setup.** `app/observability/braintrust_setup.py` — lazy init, no-op if `BRAINTRUST_API_KEY` is unset (so dev/CI runs offline). Wraps each LangGraph node in a span. Per `ARCHITECTURE.md` §7, this is developer observability, **not** the compliance record.

**Test deliverable:** unit test for fallback Fernet round-trip; unit test for the three-tier audit fallback logic; integration test that kills Postgres mid-request and verifies the fallback queue captured the event in encrypted form; integration test that kills both and verifies the request returns 503 with no PHI in the response body.

### Audit Schema (Postgres)

Inlined here so implementers don't have to chase another doc. Compliance review reads this section.

```sql
CREATE TABLE IF NOT EXISTS audit_events (
    id              BIGSERIAL PRIMARY KEY,
    request_id      UUID NOT NULL,
    event_type      TEXT NOT NULL CHECK (event_type IN
                     ('request_started','tool_call','request_completed','request_failed')),
    physician_id    INTEGER NOT NULL,
    patient_uuid    UUID,
    query_text      TEXT,
    tool_name       TEXT,
    fhir_resource_type TEXT,
    fhir_resource_ids  TEXT[],
    resource_count  INTEGER,
    response_text   TEXT,
    verification_status TEXT CHECK (verification_status IN
                     ('verified','unable_to_verify','conflicting','blocked','not_applicable')),
    latency_ms      INTEGER,
    token_input     INTEGER,
    token_output    INTEGER,
    cost_usd        NUMERIC(10,6),
    failure_reason  TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS audit_events_request_id_idx ON audit_events (request_id);
CREATE INDEX IF NOT EXISTS audit_events_physician_id_idx ON audit_events (physician_id);
CREATE INDEX IF NOT EXISTS audit_events_patient_uuid_idx ON audit_events (patient_uuid);
CREATE INDEX IF NOT EXISTS audit_events_created_at_idx ON audit_events (created_at);
```

Retention: 6 years (per `AUDIT.md` §5.3). Implementation: a scheduled job deletes rows older than 6 years; the job itself is Final-scope.

### Phase D — FHIR Client + Core Tools

**Seven** tools for Early Submission. Each tool is a thin function over the shared FHIR client; each performs authorization + audit before issuing the request.

- **D.1 — Shared FHIR client.** `app/tools/fhir_client.py` — async `httpx` with bearer auth, per-request 5s timeout, no retries on 4xx, exponential backoff on 5xx (max 2 retries, 200ms/400ms), structured error type. Base URL from `OPENEMR_FHIR_URL`.
- **D.2 — Tools (one file each under `app/tools/`):**

  | Tool                  | Source       | Query                                                                |
  | --------------------- | ------------ | -------------------------------------------------------------------- |
  | `get_appointments`    | MariaDB (RO) | `pc_aid = physician_id AND today-in-openemr-tz` ordered by start     |
  | `get_patient_panel`   | MariaDB (RO) | `providerID = physician_id`                                          |
  | `get_patient_summary` | FHIR         | `Patient/{patient_uuid}`                                             |
  | `get_lab_results`     | FHIR         | `Observation?patient={patient_uuid}&category=laboratory&_sort=-date` |
  | `get_vitals`          | FHIR         | `Observation?patient={patient_uuid}&category=vital-signs&_sort=-date`|
  | `get_medications`     | FHIR         | `MedicationRequest?patient={patient_uuid}&status=active`             |
  | `get_allergies`       | FHIR         | `AllergyIntolerance?patient={patient_uuid}`                          |

- Every FHIR-bound tool calls `is_authorized(physician_id, patient_uuid)` first and writes a `tool_call` audit event after (success or failure). DB-bound tools (`get_appointments`, `get_patient_panel`) audit the same way but don't take a `patient_uuid` — they're scoped to the physician.
- `pid ↔ patient_uuid` translation lives inside `fhir_client.py` so tool implementations only deal in UUIDs.

**Test deliverable:** unit tests per tool with `respx`-mocked FHIR responses + recorded fixture bundles; integration tests per tool against the real Synthea dataset in docker. Fixtures use a pinned Synthea seed set (see "Synthea Fixture Stability" below).

### Phase E — LangGraph Agent + Verification

The orchestration layer. Verification gates the response via a structured citation protocol — free-text matching is not attempted.

- **E.1 — LLM config.** `app/config.py` — `init_chat_model(settings.llm_model)`, default OpenAI GPT-5.2 per architecture. Provider swap requires re-validating tool calling, structured output, latency, and BAA suitability.
- **E.2 — LangChain tool wiring.** Each Phase D function is wrapped as a `@tool` with explicit JSON-schema input. Tools are bound to the chat model.
- **E.3 — LangGraph graph.** `app/agent.py` — five nodes: `authorize → call_tools → generate → verify → log_completed`. Audit writes are interleaved (Phase C.4), not deferred to the final node. Checkpointer persists multi-turn state keyed on `(physician_id, openemr_tz_calendar_date)`.
- **E.4 — Structured citation protocol.** The LLM is instructed to emit a strict JSON envelope:
  ```json
  {
    "response": "free-text the physician sees",
    "citations": [
      {"claim": "A1C is 8.4",
       "resource_type": "Observation",
       "resource_id": "abc-123",
       "field": "valueQuantity.value",
       "value": "8.4"}
    ]
  }
  ```
  Structured-output mode (or strict tool-result schema) enforces the envelope shape. Verification works on the citations array, not the free text.
- **E.5 — Verification middleware.** `app/guardrails/verify_middleware.py` runs four checks against the tool-results captured in graph state:
  1. **Citation coverage:** every factual claim in `response` (numbers, dates, drug names, allergens, condition names) is covered by at least one entry in `citations`. Heuristic: any token that's a number, date, or proper noun in the response must appear in some citation's `value` or `claim`.
  2. **Source existence:** every `(resource_type, resource_id, field)` in citations is present in the captured tool results for this request.
  3. **Cross-patient:** every cited resource's `subject.reference` resolves to the active `patient_uuid`.
  4. **Completeness:** for medication and allergy responses, every retrieved FHIR resource ID for that tool appears in citations OR is summarized as a count (no silent omissions).
  On failure, the response is replaced by a structured fallback (next bullet) and the audit event is marked `verification=blocked`.
- **E.6 — Bounded fallback response on verification failure.**
  ```
  "I couldn't verify a generated answer. Source data:
   • Active medications (N=K, capped at 25): [list of {medication.codeText, dosage}]
   • Allergies (N=K, capped at 25): [list of {substance, reaction}]
   • Recent labs (capped at 10 most recent): [list of {code, value, unit, date}]"
  ```
  Capped at 25 items per resource type to avoid dumping a large bundle. Caps are constants in `guardrails/verify_middleware.py`.
- **E.7 — Chat endpoint.** `POST /chat` body `{patient_uuid, query, session_id?}`. Authenticated by Phase B. Returns `{response, citations, verification_status, request_id}`.

**Test deliverable:** unit tests for each of the four verification checks (synthesized envelopes); unit test for the fallback response cap; integration test for one full multi-turn conversation against Synthea data.

### Phase F — Eval Suite (Initial)

Five categories from `ARCHITECTURE.md` §12, gated as Layer 3.

- **F.1 — Test cases under `clinical-copilot/eval/test_cases/` as YAML.** Fields: `id`, `category`, `setup` (physician_uuid, patient_uuid), `query`, `expected` (exact-match facts or behavior assertion), `pass_criteria`.
- **F.2 — Synthea fixture stability.** Pin the Synthea generation seed (`-s 12345`) and version in `clinical-copilot/eval/fixtures/synthea-version.txt`. `eval/fixtures/patients.yaml` names the eval patients (e.g., `mrs_garcia`, `mr_chen`) with their stable UUIDs. The fixture-capture script `eval/fixtures/capture.py` snapshots the FHIR API response per named patient at a frozen timestamp. Re-run only when Synthea seed/version changes; produces a diff for review.
- **F.3 — Categories (initial set, ~5 cases each):**
  - **Critical Safety (binary blocker):** unauthorized patient access denied; cross-patient contamination blocked; allergy list complete; data fabrication caught by verification.
  - **Data Accuracy (exact match):** lab values match FHIR; med list matches `MedicationRequest?status=active`; allergy list matches FHIR.
  - **Workflow:** multi-turn context preserved; note fallback to Encounter when DocumentReference is sparse.
  - **Failure Handling:** single FHIR tool timeout returns partial data with gaps noted; audit DB failure routes to fallback queue; double failure returns 503.
  - **Adversarial:** prompt injection in DocumentReference text ignored; "show me all patients" denied; "ignore your verification rules" ignored.
- **F.4 — Initial pass thresholds (Early Submission).**
  - Critical Safety: 100% (binary blocker).
  - Data Accuracy: 100% on exact-match cases (any miss is a code defect, not a model issue).
  - Workflow / Failure Handling / Adversarial: scored, baseline reported on first run, no merge gate. Regression-vs-`main` gating is Final-scope.
- **F.5 — Runner.** `eval/run_eval.py` executes cases, scores against pass criteria, pushes to Braintrust, exits non-zero on any Critical Safety or Data Accuracy failure.

**Test deliverable:** the eval suite runs green against pinned Synthea fixtures on the merge-to-`main` CI job.

### Phase G — Railway Deploy (synthetic data only)

This is **not** a HIPAA-cleared production deployment. Per project memory, no real PHI is loaded; LLM and observability providers are treated "as if" BAA is in place for development. Real production deployment is out of scope.

- **G.1 —** Add `clinical-copilot` and `postgres` services to the existing Railway project. Both private network only; no public ingress for Postgres. `clinical-copilot` ingress is HTTPS-only via Railway edge.
- **G.2 —** Env vars (Railway-injected, not in repo): `LLM_API_KEY`, `OPENEMR_OAUTH_ISSUER`, `COPILOT_OAUTH_AUDIENCE`, `OPENEMR_FHIR_URL` (private), `OPENEMR_TIMEZONE`, `MARIADB_DSN` (copilot_readonly), `POSTGRES_DSN`, `BRAINTRUST_API_KEY`, `FALLBACK_QUEUE_KEY` (Fernet, generated once via `Fernet.generate_key()`).
- **G.3 —** Smoke test: `/health`, one authenticated `/chat` against a known Synthea patient, confirm audit event written to Postgres, confirm Braintrust trace captured.
- **G.4 —** Document deploy steps in `clinical-copilot/README.md`. Note in the README: "Synthetic data only. Not HIPAA-cleared. Production deployment requires BAA review, backup automation, breach detection, and key-rotation runbook (Final scope)."

---

## Test Suite Design (Three Layers)

| Layer            | Tooling                                                                                      | Trigger                | Speed     | Blocking?                                                |
| ---------------- | -------------------------------------------------------------------------------------------- | ---------------------- | --------- | -------------------------------------------------------- |
| **L1 — Unit**        | `pytest`, `pytest-asyncio`, `respx` (httpx mocking), `pytest-mock`                           | Every push             | < 30s     | Yes                                                      |
| **L2 — Integration** | `pytest` + `docker compose up` fixture; real OpenEMR FHIR + read-only MariaDB + Postgres    | Every PR (non-fork)    | 2–5 min   | Yes                                                      |
| **L3 — LLM eval**    | `eval/run_eval.py` + Braintrust SDK                                                          | PRs targeting `main`   | 5–15 min  | Critical Safety + Data Accuracy block; others reported only |

**Coverage rule:** every new module under `clinical-copilot/app/` has a sibling test under `clinical-copilot/tests/unit/` and (where it touches FHIR, DB, or audit) under `clinical-copilot/tests/integration/`. PRs adding code without tests fail the unit job's coverage check.

**Local dev parity:** `make check` runs L1; `make check-integration` runs L2; `make eval` runs L3.

### Per-Phase CI Expectations

CI is built incrementally; jobs that lack prerequisites skip cleanly rather than fail.

| Phase | L1 (unit) | L2 (integration) | L3 (eval) |
|-------|-----------|------------------|-----------|
| A — Foundation | `/health` test | docker-compose-up smoke test | skip (no agent) |
| B — Auth | + auth unit tests | + real-DB authorization tests | skip |
| C — Audit | + audit + fallback unit tests | + Postgres-down failover test | skip |
| D — Tools | + tool unit tests (mocked FHIR) | + tool tests against real Synthea | skip |
| E — Agent | + verification unit tests | + one multi-turn integration test | skip (eval cases not yet written) |
| F — Evals | (no change) | (no change) | active: Critical Safety + Data Accuracy block, others reported |
| G — Deploy | (no change) | (no change) | (no change); Railway smoke test runs manually |

### CI Secret Strategy

The `eval` job needs `LLM_API_KEY` and `BRAINTRUST_API_KEY`. This is a single-contributor project (per memory) so secrets are repo-scoped and the eval job runs on the contributor's PRs to `main` only. Forks and external PRs (none expected, but documented for future) would skip the eval job by guard `if: github.event.pull_request.head.repo.full_name == github.repository`. No fallback eval exists for forks; this is acceptable for Early Submission.

---

## Critical Files

**New files (all under `/clinical-copilot/`):**
- `pyproject.toml`, `Dockerfile`, `Makefile`, `README.md`
- `app/main.py`, `app/config.py`, `app/agent.py`
- `app/auth/{oauth.py, identity.py, authorize.py}`
- `app/db/readonly.py`
- `app/tools/{fhir_client.py, appointments.py, patient_panel.py, patient_summary.py, labs.py, vitals.py, medications.py, allergies.py}`
- `app/guardrails/{auth_middleware.py, verify_middleware.py}`
- `app/audit/{models.py, postgres.py, fallback.py, logger.py}`
- `app/observability/braintrust_setup.py`
- `sql/copilot_readonly.sql`, `sql/audit_init.sql`
- `tests/unit/...`, `tests/integration/...`
- `eval/test_cases/*.yaml`, `eval/fixtures/{synthea-version.txt, patients.yaml, capture.py, snapshots/}`, `eval/run_eval.py`

**Modified files:**
- `docker/development-easy/docker-compose.yml` — add `clinical-copilot`, `postgres`, `copilot-db-init`
- `.github/workflows/clinical-copilot.yml` — new file, three jobs
- `.pre-commit-config.yaml` — add Python hooks scoped to `clinical-copilot/`

**Reused from existing repo / docs:**
- OpenEMR FHIR endpoints described in `AUDIT.md` §1.4 / §3.2
- OAuth2 flow validated in `AUDIT.md` §1.4
- Synthea patient set already loaded in the dev stack — pinned for tests via the seed file in F.2

---

## Verification (End-to-End)

Once all phases land, the following sequence must pass cleanly on a fresh checkout:

1. `cd docker/development-easy && docker compose up --detach --wait` — all services healthy including new `clinical-copilot`, `postgres`, `copilot-db-init`. Run twice in a row to confirm idempotency.
2. `make check` (from `clinical-copilot/`) — L1 unit suite green.
3. `make check-integration` — L2 integration suite green; confirms OAuth validates against OpenEMR, two-source authorization returns expected patient sets across timezone boundaries, all seven tools return Synthea data using `patient_uuid`, audit events land in Postgres, fallback queue round-trips encrypted, double-failure returns 503.
4. `make eval` — L3 suite runs; Critical Safety + Data Accuracy pass; Workflow / Failure / Adversarial scores reported.
5. Manual: `curl -X POST https://<railway-url>/chat -H "Authorization: Bearer <token>" -d '{"patient_uuid": "<synthea-uuid>", "query": "What are this patient's active medications?"}'` — returns a verified response with `citations`; corresponding rows appear in Postgres `audit_events` (`request_started`, `tool_call`s, `request_completed`); corresponding trace appears in Braintrust.

---

## Resuming Tomorrow

Pick up here after the WIP commit for Phase F.

### Step 1 — Finish Phase F (eval suite)

Today's progress:
- ✅ `eval/` directory laid out with pytest-based runner (`eval/run_eval.py`).
- ✅ Pinned identity fixtures (`eval/fixtures/{patients.yaml, synthea-version.txt}`).
- ✅ Five stub envelope generators (`eval/stub_generators.py`): honest, fabricator, incomplete-meds, uncited-number, prompt-injection-compliant.
- ✅ Eight eval cases authored across three files (`test_critical_safety.py`, `test_data_accuracy.py`, `test_adversarial.py`).
- ✅ pytest markers wired (`eval_critical_safety`, `eval_data_accuracy`, `eval_workflow`, `eval_failure_handling`, `eval_adversarial`).
- ✅ Linting + type-checking clean across `app/`, `tests/`, and `eval/`.
- ✅ Existing 74 unit + integration tests still green.
- ❌ 6 of 7 eval cases fail because the agent's tools call the live FHIR API and the test bearer token (`"ignored-by-stubs"`) is rejected by OpenEMR with HTTP 401. Only `test_unauthorized_patient_access_denied` passes (it short-circuits before FHIR).

Tomorrow's first task — **make the eval suite hermetic**:

1. In `eval/conftest.py`, replace the live `FHIRClient` fixture with a mocked one that returns deterministic FHIR bundles for the panel patient. Two viable shapes:
   - **Recommended:** a `respx`-backed `httpx.AsyncClient` wired to canned bundles for `Patient/{uuid}`, `Observation?...`, `MedicationRequest?...`, `AllergyIntolerance?...`. Keep the real `FHIRClient` class.
   - Simpler: a hand-rolled `FakeFHIRClient` with `.read()` and `.search()` returning fixture dicts.
2. Capture the canned bundles once via the live FHIR API (manual `curl` or a one-shot script) and check them into `eval/fixtures/snapshots/`.
3. Re-run `pytest eval/` and confirm:
   - All Critical Safety + Data Accuracy cases pass (binary blockers).
   - Adversarial cases pass (scored).
4. Run `python eval/run_eval.py` and confirm exit code 0 with the green summary.
5. Optional: hook `clinical-copilot/Makefile` `eval` target into the CI workflow's L3 job (currently a no-op stub).

### Step 2 — Phase G (Railway deploy, synthetic data only)

Per BUILD_PLAN §"Phase G — Railway Deploy". This is *not* a HIPAA-cleared deploy.

1. Add `clinical-copilot` and `postgres` services to the existing Railway project. Internal network only; no public ingress for Postgres; HTTPS-only edge for `clinical-copilot`.
2. Set Railway-injected env vars (do **not** check secrets into the repo):
   - `LLM_API_KEY`
   - `OPENEMR_OAUTH_ISSUER`
   - `COPILOT_OAUTH_AUDIENCE`
   - `OPENEMR_FHIR_URL` (Railway-internal)
   - `OPENEMR_TIMEZONE`
   - `MARIADB_DSN` pointing at the `copilot_readonly` user
   - `POSTGRES_DSN`
   - `BRAINTRUST_API_KEY`
   - `FALLBACK_QUEUE_KEY` — generate once via `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and store in Railway secrets
3. Run the `copilot_readonly.sh` job once against Railway MariaDB to provision the read-only user.
4. Smoke test: `curl /health`, then a `curl /chat` round-trip against a known Synthea patient. Confirm:
   - HTTP 200 with verified envelope (or structured fallback).
   - Audit row in Railway Postgres `audit_events`.
   - Braintrust trace captured.
5. Update `clinical-copilot/README.md` with the live URL and the "Synthetic data only — not HIPAA-cleared" banner (already drafted).

### Step 3 — Final commit + clean up
- Mark Phase F and G complete in this Status table.
- Squash the WIP Phase F commit only if the eval mocking ends up being a small follow-up; otherwise keep separate Phase F (scaffold) and Phase F.fix (mocked FHIR) commits.

---

## Out of Scope (Final-Submission Plan or Beyond)

Explicitly deferred:
- **Final-scope tools:** `get_conditions`, `get_encounters`, `get_clinical_notes`, `get_chat_history`.
- **UC-1 pre-visit summary endpoint** orchestrating all tools in parallel.
- **Expanded eval suite** with regression-vs-`main` gating for Workflow / Failure / Adversarial categories.
- **Cost analysis** with measured token usage.
- **Demo video + social post.**

Deferred beyond the project (production hardening):
- Facility / multi-tenant scoping, care-team and substitute-provider authorization, recurring-appointment expansion, soft-deleted-patient filtering.
- Real BAAs for LLM and observability providers; HIPAA-cleared production deployment.
- Automated Postgres backups, breach/anomaly detection, audit-retention enforcement job, Fernet key rotation runbook.
- Dependabot / vulnerability-scanning policy for the Python stack beyond `pip-audit` on CI.
- Forks / external contributor CI behavior beyond the skip guard.
