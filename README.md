[![Syntax Status](https://github.com/openemr/openemr/actions/workflows/syntax.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/syntax.yml)
[![Styling Status](https://github.com/openemr/openemr/actions/workflows/styling.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/styling.yml)
[![Testing Status](https://github.com/openemr/openemr/actions/workflows/test.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/test.yml)
[![JS Unit Testing Status](https://github.com/openemr/openemr/actions/workflows/js-test.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/js-test.yml)
[![PHPStan](https://github.com/openemr/openemr/actions/workflows/phpstan.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/phpstan.yml)
[![Rector](https://github.com/openemr/openemr/actions/workflows/rector.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/rector.yml)
[![ShellCheck](https://github.com/openemr/openemr/actions/workflows/shellcheck.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/shellcheck.yml)
[![Docker Compose Linting](https://github.com/openemr/openemr/actions/workflows/docker-compose-lint.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/docker-compose-lint.yml)
[![Dockerfile Linting](https://github.com/openemr/openemr/actions/workflows/hadolint.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/hadolint.yml)
[![Isolated Tests](https://github.com/openemr/openemr/actions/workflows/isolated-tests.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/isolated-tests.yml)
[![Inferno Certification Test](https://github.com/openemr/openemr/actions/workflows/inferno-test.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/inferno-test.yml)
[![Composer Checks](https://github.com/openemr/openemr/actions/workflows/composer.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/composer.yml)
[![Composer Require Checker](https://github.com/openemr/openemr/actions/workflows/composer-require-checker.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/composer-require-checker.yml)
[![API Docs Freshness Checks](https://github.com/openemr/openemr/actions/workflows/api-docs.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/api-docs.yml)
[![codecov](https://codecov.io/gh/openemr/openemr/graph/badge.svg?token=7Eu3U1Ozdq)](https://codecov.io/gh/openemr/openemr)

[![Backers on Open Collective](https://opencollective.com/openemr/backers/badge.svg)](#backers) [![Sponsors on Open Collective](https://opencollective.com/openemr/sponsors/badge.svg)](#sponsors)

---

# AgentForge — Clinical Co-Pilot (Fork)

This fork is the foundation for the **AgentForge Clinical Co-Pilot** project (Gauntlet AI, Austin admission track). Goal: embed a verifiable, source-attributed AI agent into OpenEMR so a physician can recall what matters about a patient in the 90 seconds between rooms — without hallucinations.

The original OpenEMR README is preserved [below](#openemr).

> **PHI policy:** This stack uses synthetic data only. Per project rules, treat all LLM providers as if a BAA is in place and no data is used for training. **Never** load real patient data into this environment.

## Week 1 Baseline vs Week 2 Multimodal Work

**Week 1 baseline** is the read-only Clinical Co-Pilot already embedded next
to OpenEMR. It authenticates against the current chart context, reads
structured OpenEMR/FHIR data, verifies citations against retrieved resources,
logs audit events, and runs the deterministic eval suite described in
`clinical-copilot/README.md` and `ARCHITECTURE.md`.

**Week 2 multimodal work** adds document extraction and guideline evidence
retrieval on top of that baseline. Source files still upload through OpenEMR's
existing Documents UI and are read back by the agent through FHIR
`DocumentReference`/`Binary`. Extracted document facts live in the agent's
Postgres sidecar tables and cite back to the OpenEMR document; they are not
silently written into OpenEMR labs, medications, allergies, or demographics.
The Week 2 architecture contract is `W2_ARCHITECTURE.md`, and the short working
implementation checklist is `W2_MVP_IMPLEMENTATION_PLAN.md`.

## Stage 1 — Run It Locally

This is the documented setup that produced the working environment used for the audit and agent build.

### Prerequisites

| Requirement | Version used | Notes |
| --- | --- | --- |
| macOS / Linux / WSL2 | macOS 15 (Darwin 25.3.0) | |
| Docker Engine | 29.4.1 | |
| Docker Compose plugin | v5.1.3 | Ships with Docker Desktop on macOS |
| Free disk space | ~15 GB | Images + MariaDB volume + node_modules + vendor |
| Free RAM | ≥ 6 GB | 7 containers run concurrently |

The host needs **only Docker** — PHP, Node, Composer, MariaDB, Java (for Synthea), etc. all run inside the `openemr` container. Do not install them on the host.

### Bring up the stack

```bash
cd docker/development-easy
docker compose up --detach --wait
```

First run pulls ~10 images and runs the OpenEMR install scripts inside the `openemr` container; expect **5–15 minutes**. The `--wait` flag blocks until every container's healthcheck passes.

Containers and exposed ports:

| Service | Port (host) | Purpose |
| --- | --- | --- |
| `openemr` | `8300` (HTTP), `9300` (HTTPS) | OpenEMR web app + REST/FHIR API + Swagger |
| `mysql` (MariaDB 11.8) | `8320` | Primary EHR database |
| `phpmyadmin` | `8310` | DB browser |
| `couchdb` | `5984`, `6984` | Patient document storage backend |
| `mailpit` | `8025` (UI), `1025` (SMTP) | Captures outbound email |
| `selenium` | `4444`, `7900` (VNC) | Browser grid for E2E tests |
| `openldap` | (internal) | Directory for LDAP-auth flows |

Verify health:

```bash
docker compose ps                                       # all services should be (healthy)
curl -sk -o /dev/null -w "%{http_code}\n" http://localhost:8300/   # 302 -> login redirect
```

### Load demo users, ACL roles, and seed patients

```bash
docker compose exec openemr /root/devtools dev-reset-install-demodata
docker compose restart couchdb        # required after any dev-reset (CONTRIBUTING.md §11)
```

This wipes the database and reinstalls OpenEMR with the canned demo dataset: 7 ACL groups (`Administrators`, `Physicians`, `Clinicians`, `Front Office`, `Accounting`, `Emergency Login`, plus portal), the matching role-scoped users below, and 3 baseline demo patients.

| Username | Password | Role | Use case for the agent build |
| --- | --- | --- | --- |
| `admin` | `pass` | Administrators | Setup, audit, admin-only API calls |
| `physician` | `physician` | Physicians | **Primary agent persona** (full-chart access) |
| `clinician` | `clinician` | Clinicians | Restricted-write nurse/MA persona |
| `accountant` | `accountant` | Accounting | Negative-test: should **not** read clinical notes |
| `receptionist` | `receptionist` | Front Office | Negative-test: scheduling-only access |

Confirm via the database:

```bash
docker compose exec mysql mariadb -uroot -proot openemr \
  -e "SELECT username, fname, lname FROM users WHERE active=1;"
```

### Seed realistic patient data (Synthea)

Demo data alone is not enough for the agent — the 3 canned patients have only fragments of clinical history. The realistic dataset comes from [Synthea](https://github.com/synthetichealth/synthea), which generates clinically coherent patient lifetimes (longitudinal encounters, problems, medications, labs, vitals) and imports them as CCDA documents. This is what the audit and the agent eval suite run against.

```bash
docker compose exec openemr /root/devtools import-random-patients 50
```

Each patient takes ~1.3s in dev-mode (audit log bypassed). 50 patients took ~70 seconds end-to-end on this machine.

After import you should see roughly:

| Table | Count after Stage 1 |
| --- | --- |
| `patient_data` | **52** (3 demo + 49 Synthea — Synthea occasionally collides) |
| `form_encounter` | ~2,100 |
| `lists` (problem list) | ~1,560 |
| `prescriptions` | ~270 |
| `procedure_result` (labs) | ~12,200 |
| `form_vitals` | ~50 |

Quick sanity check:

```bash
docker compose exec mysql mariadb -uroot -proot openemr -sN -e "
  SELECT 'patients', COUNT(*) FROM patient_data
  UNION ALL SELECT 'encounters', COUNT(*) FROM form_encounter
  UNION ALL SELECT 'lab_results', COUNT(*) FROM procedure_result;"
```

To bump volume later (e.g., for load tests): `docker compose exec openemr /root/devtools import-random-patients 500`.

### Verify in the browser

1. Open <http://localhost:8300/> and log in as `physician` / `physician`.
2. *Patients → Patients/Clients → Patients* — the Synthea patients (e.g., `Alessandra932 Ward668`, `Alva958 Moen819`) appear with populated demographics.
3. Open any Synthea patient — the chart should show problems, medications, vitals, and lab results imported from the CCDA.
4. <https://localhost:9300/swagger> exposes the REST + FHIR API surface that the agent will call.
5. <http://localhost:8310/> (phpMyAdmin, `root`/`root`) for direct DB inspection.

### Stop / reset / clean rebuild

```bash
docker compose stop                      # pause; volumes persist
docker compose down                      # remove containers; volumes persist
docker compose down --volumes            # nuclear: delete DB and all volumes
docker compose exec openemr /root/devtools dev-reset-install-demodata  # reset DB only
```

### Setup gotchas hit during this run

- **Compose plugin "missing" before Docker Desktop's first launch.** `docker --version` worked but `docker compose version` failed with `unknown command: docker compose`. Docker Desktop installs the plugin under `/Applications/Docker.app/Contents/Resources/cli-plugins/` but the CLI only discovers it after the daemon is started once via `open -a Docker`.
- **CouchDB must be restarted** after `dev-reset-install-demodata` (and the other reset variants) — the openemr container regenerates its config and CouchDB needs to pick up the new credentials. Documented in `CONTRIBUTING.md` §11.
- **`PHP Notice: ob_flush(): Failed to flush buffer`** appears repeatedly during the Synthea import. This is harmless — `import_ccda.php` uses `ob_flush()` to stream progress when run via the web UI; the CLI path has no output buffer. CCDAs continue to import successfully.
- **First `docker compose up` is slow** (5–15 min) because of image pulls plus an in-container `composer install` and `npm` build. Subsequent `up` commands take ~30 seconds.

## Stage 2 — Deploy It

**Deployed URL:** <https://openemr-production-7eba.up.railway.app>

Login: `admin` / *(stored as `OE_PASS` env var on the `openemr` service in the Railway dashboard, also in `~/.config/agentforge/railway-creds.env` on the dev machine — never committed to this repo).* The deployed DB mirrors the local Stage 1 dataset: 52 patients, 9 role-scoped users (`admin`, `physician`, `clinician`, `accountant`, `receptionist`, `ExternalProvider`, `zhportal`). See *Public-URL security caveats* below for what that means for sharing the URL.

### Architecture

Hosted on **[Railway](https://railway.com/)** in a single project (`agentforge-openemr`) with two services on Railway's private network:

```
┌──────────────────────────────────────────────────────────────┐
│ Railway project: agentforge-openemr                          │
│                                                              │
│  Public                                                      │
│   ─── HTTPS ───►  ┌───────────────────────────┐              │
│  (Railway edge)   │  openemr                  │              │
│                   │  openemr/openemr:latest   │              │
│                   │  ─ vol: /sites (5 GB)     │              │
│                   └─────────────┬─────────────┘              │
│                                 │ private DNS                │
│                                 │ mariadb.railway.internal   │
│                                 ▼                            │
│                   ┌───────────────────────────┐              │
│                   │  mariadb                  │              │
│                   │  mariadb:11.8.6           │              │
│                   │  ─ vol: /var/lib/mysql    │              │
│                   │      (5 GB)               │              │
│                   └───────────────────────────┘              │
└──────────────────────────────────────────────────────────────┘
```

The dev-only services (phpMyAdmin, Mailpit, OpenLDAP, Selenium, CouchDB) are intentionally dropped — phpMyAdmin's job is filled by the Railway dashboard, the others aren't on the agent's critical path. CouchDB-backed document storage can be added as a third service if the audit calls it out as needed.

### Why Railway (Stage 2 stack decision)

This stack was picked over Fly.io / Render / a raw VPS for three reasons:

1. **The agent goes here too.** Stage 5 will add a Python/Node agent service to this same project — Railway supports it as just one more service, no platform shift.
2. **`*.up.railway.app` ships HTTPS for free.** OpenEMR's REST + FHIR APIs reject some flows over plain HTTP; auto-TLS at the edge removes a setup step.
3. **Per-service env vars + volumes are CLI-driven.** Reproducible deploys for an assignment timeline; Fly's `fly.toml` files were more setup for the same outcome.

Realistic cost for the project window: $5–10. Pause services in the dashboard when not actively demoing.

### Reproducing the deploy

```bash
brew install railway
railway login
cd /path/to/openemr
railway init --name agentforge-openemr

# Generate strong creds (don't commit these)
MARIADB_ROOT_PW=$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-24)
OE_DB_PW=$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-24)
OE_ADMIN_PW=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-18)

# MariaDB
railway add --service mariadb \
  --image "mariadb:11.8.6@sha256:78a5047d3ba33975f183f183c2464cc7f1eab13ec8667e57cc9a5821d6da7577" \
  --variables "MYSQL_ROOT_PASSWORD=$MARIADB_ROOT_PW" \
  --variables "MYSQL_DATABASE=openemr" \
  --variables "MYSQL_USER=openemr" \
  --variables "MYSQL_PASSWORD=$OE_DB_PW"
railway service mariadb
railway volume add --mount-path /var/lib/mysql

# OpenEMR (uses Railway reference variables to read the DB creds)
railway add --service openemr \
  --image "openemr/openemr:latest@sha256:1d8073d3acfc15b53e771f264b84c0be41a0f0c998f413af39811e1c2e5d8061" \
  --variables 'MYSQL_HOST=${{mariadb.RAILWAY_PRIVATE_DOMAIN}}' \
  --variables 'MYSQL_ROOT_PASS=${{mariadb.MYSQL_ROOT_PASSWORD}}' \
  --variables 'MYSQL_USER=openemr' \
  --variables 'MYSQL_PASS=${{mariadb.MYSQL_PASSWORD}}' \
  --variables "OE_USER=admin" \
  --variables "OE_PASS=$OE_ADMIN_PW" \
  --variables "PORT=80"
railway service openemr
railway volume add --mount-path /var/www/localhost/htdocs/openemr/sites
railway domain --port 80   # generates *.up.railway.app
```

First boot runs OpenEMR's installScripts inside the container (DB schema + admin user creation) and takes ~3–4 minutes. After that the public URL serves a 302 to `/interface/login/login.php`.

### Deploy gotchas hit during this run

- **Railway `--database` flag doesn't include MariaDB** — only `postgres`, `mysql`, `redis`, `mongo`. Use `--image mariadb:...` instead so the dev/prod parity stays clean (dev compose explicitly uses MariaDB, not MySQL).
- **`railway volume add --service` panics** in CLI 4.43.0; you must `railway service <name>` first to pin the active service, then `railway volume add --mount-path ...`. Documented as `volume.rs:571` unwrap on `None`.
- **`railway ssh` fails with "Host key verification failed"** for newly-deployed services. CLI 4.43.0 issue — registering an SSH key, even with `--identity-file`, doesn't help; ssh-keyscan returns nothing for `containers.railway.app`. Workaround for shell-into-container: use the Railway dashboard's web terminal.
- **`railway connect <service>` only works for managed databases** (Postgres, MySQL, Mongo, Redis), not Docker-deployed MariaDB — it errors `No supported database found in service`.
- **Don't use `railway domain --port 3306` to expose MariaDB.** Railway's edge is HTTPS-only and won't proxy MySQL protocol. The accidental `mariadb-production-318a.up.railway.app` domain created during this run is harmless (the proxy drops non-HTTP traffic) but should be removed in the dashboard. **TODO: remove via Railway dashboard → mariadb → Settings → Networking.**
- **OpenEMR's split-key encryption breaks if you restore a DB on top of an existing `sites/` volume.** The `keys` table in the DB and a file under `sites/default/documents/logs_and_misc/methods/` form a matched pair. Migrate by dumping local *without* the `keys` table, deleting the Railway sites volume + dropping the DB, redeploying openemr to regenerate a fresh matched pair, then importing the keys-stripped dump. (Found this the hard way — every page 500'd with `Key in drive is not compatible (ie. can not be decrypted) with key in database`.)

### Seeding the production DB with realistic data

After Stage 2 was first up, we mirrored the local 52-patient + Synthea dataset onto Railway:

```bash
# 1) On Railway dashboard: mariadb service → Settings → Networking → Generate TCP Proxy Domain → port 3306.
#    You'll get an endpoint like switchback.proxy.rlwy.net:19081.
TCP_HOST=switchback.proxy.rlwy.net   # replace with your endpoint
TCP_PORT=19081

source ~/.config/agentforge/railway-creds.env

# 2) Drop & recreate the openemr DB on Railway (clears any prior install state)
docker exec -i development-easy-mysql-1 mariadb \
  -h "$TCP_HOST" -P "$TCP_PORT" -uroot -p"$MARIADB_ROOT_PW" \
  -e "DROP DATABASE openemr; CREATE DATABASE openemr CHARACTER SET utf8mb4;"

# 3) Delete + recreate the openemr volume on Railway (wipes drive-half of split key)
railway volume delete --volume openemr-volume --yes
railway service openemr
railway volume add --mount-path /var/www/localhost/htdocs/openemr/sites
railway redeploy --service openemr --yes
# Wait until https://openemr-production-7eba.up.railway.app/ returns HTTP 302
# Then GET /interface/login/login.php?site=default once to trigger key generation in the DB.

# 4) Dump local, strip the keys table, import to Railway
docker exec development-easy-mysql-1 sh -c "
  mariadb-dump -uroot -proot --single-transaction --routines --triggers --events \
    --add-drop-table --no-tablespaces openemr > /tmp/dump.sql
  awk '
    /^-- Table structure for table .keys./    { skip=1 }
    /^-- Table structure for table / && !/.keys./ { skip=0 }
    /^-- Dumping data for table .keys./       { skip=1 }
    /^-- Dumping data for table / && !/.keys./    { skip=0 }
    !skip { print }
  ' /tmp/dump.sql > /tmp/dump_clean.sql
"
docker exec -e PASS="$MARIADB_ROOT_PW" development-easy-mysql-1 sh -c "
  cat /tmp/dump_clean.sql | mariadb -h $TCP_HOST -P $TCP_PORT \
    -uroot -p\"\$PASS\" --max-allowed-packet=256M openemr
"

# 5) Reset admin's password to the strong one (the dump overwrote users_secure with admin/pass)
ADMIN_HASH=$(docker exec development-easy-openemr-1 php -r "echo password_hash('$OE_ADMIN_PW', PASSWORD_BCRYPT);")
docker exec -i development-easy-mysql-1 mariadb -h "$TCP_HOST" -P "$TCP_PORT" \
  -uroot -p"$MARIADB_ROOT_PW" openemr <<EOF
UPDATE users_secure SET password='$ADMIN_HASH', last_update_password=NOW() WHERE username='admin';
EOF
```

After this, the deployed URL has the same 52 patients (3 demo + 49 Synthea) and the same role-scoped users (`admin`, `physician`, `clinician`, `accountant`, `receptionist`, `ExternalProvider`, `zhportal`) as the local dev environment.

### Public-URL security caveats

The deployed URL accepts these credentials:

| User | Password | Notes |
| --- | --- | --- |
| `admin` | (strong, in `~/.config/agentforge/railway-creds.env`) | Rotated from `pass` after seeding. |
| `physician` | `physician` | OpenEMR demo defaults — public knowledge. |
| `clinician` | `clinician` | Same. |
| `accountant` | `accountant` | Same. |
| `receptionist` | `receptionist` | Same. |
| `ExternalProvider` | `ExternalProvider` | Same. |
| `zhportal` | `zhportal` | Patient portal user. |

The role-user passwords are documented at <https://www.open-emr.org/wiki/index.php/Development_Demo#Demo_Credentials>. Anyone who finds the deployed URL can log in as any role user and exercise the agent's authorization scoping. **For the agent eval suite that's actually useful** — it's how we test that the receptionist persona can't read clinical notes a physician can. But:

- Don't share the URL on social media until the agent demo is recorded.
- Pause the Railway services from the dashboard between work sessions to drop the attack surface to zero.
- Once Stage 3 (audit) is in flight, also remove the temporary MariaDB TCP proxy domain (it was only needed for the seeding).

### Open TODOs for the deployed instance

- [ ] Remove the leftover `mariadb-production-318a.up.railway.app` HTTPS domain from MariaDB in the dashboard.
- [ ] Remove the temporary MariaDB TCP proxy domain (`switchback.proxy.rlwy.net:19081`) now that seeding is complete.
- [ ] If sharing the URL beyond the demo: rotate the role-user passwords away from OpenEMR demo defaults.

### Project deliverables (this directory)

| File | Stage | Status |
| --- | --- | --- |
| `README.md` (this section) | Stage 1 — Run It Locally | Done |
| Deployed URL | Stage 2 — public deployment | Done - <https://openemr-production-7eba.up.railway.app> |
| `AUDIT.md` | Stage 3 — full audit (security, perf, architecture, data quality, compliance) | Done |
| `USERS.md` | Stage 4 — target user + use cases | Done |
| `ARCHITECTURE.md` | Stage 5 — agent integration plan | Done |
| `clinical-copilot/eval/` | Agent evaluation suite and fixtures | Week 2 baseline tracks 57 blocking and 16 scored cases; latest pre-Week-2 Docker run on 2026-05-03 passed 51 blocking and 15 scored cases |
| `CLINICAL_COPILOT_COST_AND_DEMO_PLAN.md` | Cost model and demo script | Ready - refresh final prices and actual dev spend before submission |
| `CLINICAL_COPILOT_FINAL_SUBMISSION_ANSWERS.md` | PRD deliverable map and interview-answer prep | Ready |

---

# OpenEMR

[OpenEMR](https://open-emr.org) is a Free and Open Source electronic health records and medical practice management application. It features fully integrated electronic health records, practice management, scheduling, electronic billing, internationalization, free support, a vibrant community, and a whole lot more. It runs on Windows, Linux, Mac OS X, and many other platforms.

### Contributing

OpenEMR is a leader in healthcare open source software and comprises a large and diverse community of software developers, medical providers and educators with a very healthy mix of both volunteers and professionals. [Join us and learn how to start contributing today!](https://open-emr.org/wiki/index.php/FAQ#How_do_I_begin_to_volunteer_for_the_OpenEMR_project.3F)

> Already comfortable with git? Check out [CONTRIBUTING.md](CONTRIBUTING.md) for quick setup instructions and requirements for contributing to OpenEMR by resolving a bug or adding an awesome feature 😊.

### Support

Community and Professional support can be found [here](https://open-emr.org/wiki/index.php/OpenEMR_Support_Guide).

Extensive documentation and forums can be found on the [OpenEMR website](https://open-emr.org) that can help you to become more familiar about the project 📖.

### Reporting Issues and Bugs

Report these on the [Issue Tracker](https://github.com/openemr/openemr/issues). If you are unsure if it is an issue/bug, then always feel free to use the [Forum](https://community.open-emr.org/) and [Chat](https://www.open-emr.org/chat/) to discuss about the issue 🪲.

### Reporting Security Vulnerabilities

Check out [SECURITY.md](.github/SECURITY.md)

### API

Check out [API_README.md](API_README.md)

### Docker

Check out [DOCKER_README.md](DOCKER_README.md)

### FHIR

Check out [FHIR_README.md](FHIR_README.md)

### For Developers

If using OpenEMR directly from the code repository, then the following commands will build OpenEMR (Node.js version 24.* is required) :

```shell
composer install --no-dev
npm install
npm run build
composer dump-autoload -o
```

### Contributors

This project exists thanks to all the people who have contributed. [[Contribute]](CONTRIBUTING.md).
<a href="https://github.com/openemr/openemr/graphs/contributors"><img src="https://opencollective.com/openemr/contributors.svg?width=890" /></a>


### Sponsors

Thanks to our [ONC Certification Major Sponsors](https://www.open-emr.org/wiki/index.php/OpenEMR_Certification_Stage_III_Meaningful_Use#Major_sponsors)!


### License

[GNU GPL](LICENSE)
