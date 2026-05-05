# Railway Deployment — Clinical Co-Pilot (Phase G)

Runbook for deploying the agent service to the existing
`agentforge-openemr` Railway project. Adds two new services alongside
the existing `mariadb` + `openemr`:

- `postgres` — agent audit DB
- `clinical-copilot` — the FastAPI agent

**Synthetic data only. Not HIPAA-cleared. Not for production.**

---

## Prerequisites

- Railway CLI logged in: `railway whoami` shows the right account
- Repo linked to project: `railway status` shows
  `Project: agentforge-openemr`
- An API key for the model configured by `COPILOT_LLM_MODEL` (for example, an
  OpenAI chat model or a customer-approved equivalent)
- A Fernet key for `COPILOT_FALLBACK_QUEUE_KEY`. Generate with:
  ```bash
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```
- The MariaDB TCP proxy domain from the existing project (Settings →
  Networking → Generate TCP Proxy Domain on the `mariadb` service if
  not already created — this lets `copilot_readonly.sh` reach MariaDB
  from the dev machine)

## 1. Create the Postgres audit DB

From the `clinical-copilot/` directory:

```bash
railway add --database postgres --service postgres
```

This creates a new `postgres` service in the project. Railway auto-
generates `DATABASE_URL` and `DATABASE_PRIVATE_URL` env vars on it.

## 2. Initialize the Postgres schema

Get a TCP proxy domain on the new `postgres` service (Railway dashboard
→ postgres service → Settings → Networking → Generate TCP Proxy
Domain) and run the SQL files in order:

```bash
# Week 1 — base audit table
psql "${DATABASE_PROXY_URL}" -f sql/audit_init.sql

# Week 2 — extend audit event-type CHECK constraint
psql "${DATABASE_PROXY_URL}" -f sql/audit_event_types.sql

# Week 2 — sidecar extractions table for VLM cache
psql "${DATABASE_PROXY_URL}" -f sql/extractions_init.sql

# Week 2 — RAG corpus (requires pgvector extension; see below)
psql "${DATABASE_PROXY_URL}" -f sql/rag_init.sql
```

Where `DATABASE_PROXY_URL` is the proxy connection string from the
dashboard. Confirm the schema landed:

```bash
psql "${DATABASE_PROXY_URL}" -c "\dt"
```

You should see `audit_events`, `extractions`, and `guideline_chunks`.

**pgvector requirement.** `rag_init.sql` runs `CREATE EXTENSION IF NOT
EXISTS vector;`, which requires the pgvector extension to be installed
in the Postgres image. If the default Railway Postgres template doesn't
include it, switch the postgres service to the `pgvector/pgvector:pg16`
image (or a derived image) before running the migrations.

**Tear down the TCP proxy after schema-init is done** — keep Postgres on
the internal network only.

## 3. Provision the MariaDB read-only user

The existing `mariadb` service hosts OpenEMR's data. Create the
`copilot_readonly` user with least-privilege grants by running
`sql/copilot_readonly.sh` against the production MariaDB. Per the
deployment memory, do this through the existing TCP proxy:

```bash
# from clinical-copilot/
MYSQL_HOST=<mariadb-proxy-host> \
MYSQL_PORT=<mariadb-proxy-port> \
MYSQL_ROOT_PASSWORD=<from railway-creds.env> \
COPILOT_DB_PASSWORD=<pick a strong password — needed in step 5> \
OPENEMR_DB_NAME=openemr \
bash sql/copilot_readonly.sh
```

Confirm the user exists:

```bash
mysql -h <proxy> -P <port> -u copilot_readonly -p<password> openemr \
  -e "SELECT pid FROM patient_data LIMIT 1;"
```

## 4. Create the clinical-copilot service

```bash
# Still from clinical-copilot/, with repo linked to the project
railway add --service clinical-copilot
```

Then point the linked service at clinical-copilot:

```bash
railway service clinical-copilot
```

## 5. Set env vars on clinical-copilot

```bash
# From clinical-copilot/, with `railway service clinical-copilot` linked

railway variables \
  --set "COPILOT_LLM_MODEL=gpt-4o" \
  --set "COPILOT_LLM_API_KEY=sk-..." \
  --set "COPILOT_OPENEMR_FHIR_URL=http://openemr.railway.internal/apis/default/fhir" \
  --set "COPILOT_OPENEMR_OAUTH_ISSUER=http://openemr.railway.internal/oauth2/default" \
  --set "COPILOT_OPENEMR_OAUTH_AUDIENCE=clinical-copilot" \
  --set "COPILOT_OPENEMR_TIMEZONE=America/Chicago" \
  --set "COPILOT_MARIADB_DSN=mysql://copilot_readonly:<password-from-step-3>@mariadb.railway.internal:3306/openemr" \
  --set "COPILOT_POSTGRES_DSN=\${{postgres.DATABASE_PRIVATE_URL}}" \
  --set "COPILOT_BRAINTRUST_API_KEY=<your braintrust key — optional>" \
  --set "COPILOT_FALLBACK_QUEUE_KEY=<fernet key from prereq>" \
  --set "COPILOT_FALLBACK_QUEUE_PATH=/var/lib/copilot/fallback.db" \
  --set "COPILOT_CHECKPOINTER_PATH=/var/lib/copilot/checkpointer.db" \
  --set "COPILOT_TOOL_ITERATION_CAP=6"
```

The `${{postgres.DATABASE_PRIVATE_URL}}` syntax is Railway's reference
to the postgres service's auto-generated env var.

## 6. Add a volume for the encrypted fallback + checkpointer

In the dashboard:
- `clinical-copilot` service → Settings → Volumes → New Volume
- Mount path: `/var/lib/copilot`
- Size: 1 GB

This persists the encrypted audit fallback queue and the multi-turn
checkpointer SQLite file across container restarts.

## 7. Deploy

```bash
railway up
```

This builds the Dockerfile and deploys. Watch logs in the dashboard or
with `railway logs`.

## 8. Generate a public URL

Dashboard → `clinical-copilot` service → Settings → Networking →
Generate Domain. Note the URL — copy it into the README.

## 9. Smoke test

```bash
# Replace <url> with the generated domain
curl -s "https://<url>/health"
# {"status":"ok","version":"<git sha>"}

# Open the demo UI:
open "https://<url>/demo"
```

The `/demo` route bypasses OAuth and uses the synthetic FHIR client —
it should work end-to-end without any OpenEMR FHIR calls reaching the
production OpenEMR. Pick a patient, ask "Summarize this patient",
confirm verified prose comes back.

## 10. Verify audit + Braintrust

```bash
# Audit row landed in Postgres
psql "${DATABASE_PROXY_URL}" -c \
  "SELECT request_id, event_type, latency_ms, verification_status
   FROM audit_events ORDER BY created_at DESC LIMIT 5;"
```

If `BRAINTRUST_API_KEY` was set: open the Braintrust dashboard, pick
the `clinical-copilot` project, confirm a trace appeared with five
spans (`authorize`, `call_tools`, `generate`, `verify`,
`log_completed`).

## 11. Update the live-URL banner

Update `clinical-copilot/README.md` with the live URL + the
`Synthetic data only — not HIPAA-cleared` banner, then commit.

## Rollback

If something is wrong:
- `railway down` rolls back to the previous deployment
- For DB issues: tear down the postgres service, repeat from step 1
  (the audit table is truncatable; no PHI lives there in synthetic
  mode)
