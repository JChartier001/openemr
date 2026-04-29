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

## Deployment

Synthetic data only. Not HIPAA-cleared. Production deployment requires real BAAs, automated backups, breach detection, and a key-rotation runbook (Final scope).
