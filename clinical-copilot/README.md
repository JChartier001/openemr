# Clinical Co-Pilot

Read-only conversational agent that sits next to OpenEMR. Built for synthetic Synthea data only — **not HIPAA-cleared**.

See [`../ARCHITECTURE.md`](../ARCHITECTURE.md) for the design and [`../BUILD_PLAN.md`](../BUILD_PLAN.md) for the build sequence.

## Local development

The agent runs as a service in the OpenEMR dev compose stack:

```bash
cd ../docker/development-easy
docker compose up --detach --wait
```

When healthy, the agent is at `http://localhost:8000/health`.

## Tests

Three layers (see `../BUILD_PLAN.md`):

```bash
make check               # L1: ruff + mypy + unit tests
make check-integration   # L2: integration tests against the live compose stack
make eval                # L3: LLM eval suite (requires LLM_API_KEY + Synthea fixtures)
make audit-deps          # pip-audit dependency vulnerability scan
```

`make check-integration` expects either to be run inside the `clinical-copilot` container or with port-forwarding plus host overrides via `COPILOT_HEALTH_URL`, `COPILOT_POSTGRES_DSN`, `COPILOT_MARIADB_HOST`.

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

The `/demo` route bypasses OAuth and runs the agent against canned
synthetic FHIR data (no live OpenEMR FHIR calls). The real `/chat`
endpoint always uses the OpenEMR FHIR client and OAuth introspection.

## Deployment

See [`RAILWAY_DEPLOY.md`](./RAILWAY_DEPLOY.md) for the runbook to add
this service to the existing `agentforge-openemr` Railway project
alongside the OpenEMR + MariaDB services already deployed there.

Synthetic data only. Not HIPAA-cleared. Production deployment requires
real BAAs, automated backups, breach detection, and a key-rotation
runbook (Final scope).

## Latency snapshot (local docker, gpt-5.2-chat-latest)

Measured during Phase H wrap-up. Architecture §14 target is 3-5s for
UC-1 pre-visit summary; UC-2 conversational uses the 90-second
between-rooms window.

| Path | Cold | Warm | Notes |
|---|---|---|---|
| UC-2 conversational ("What is her latest A1C?") | ~6s | 3.7-4.9s | One ReAct tool selection LLM call + one prose LLM call |
| UC-2 multi-turn ("Give me more info") | ~6.1s | similar | Bundle preserved across turns via the SQLite checkpointer |
| UC-1 summary intent (LLM prose, no ReAct) | ~3.3s | ~3.3s | Tool selection skipped; one prose LLM call |
| Audit + verify middleware | <50ms | <50ms | Regex + dict lookups + one Postgres INSERT |

End-to-end measured via `curl --time-total`; per-step breakdown read
from `audit_events.latency_ms`.
