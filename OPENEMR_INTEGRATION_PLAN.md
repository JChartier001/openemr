# OpenEMR Integration Plan — Clinical Co-Pilot Drawer

## Status Update

This file is a historical integration plan from the initial drawer work. It still documents useful context about where the drawer lives, but its `/demo/chat`, client-credentials, and SMART-launch recommendations have been superseded.

Current embedded direction:

- The OpenEMR dashboard drawer is embedded in the patient chart and auto-opens.
- The encounter screen exposes Co-Pilot manually so it does not interrupt documentation.
- The drawer uses OpenEMR-session bootstrap, not `/demo/chat`, for the embedded workflow.
- The signed-in OpenEMR user's clinical patient-data read permission is the base access gate.
- Current PRD-readiness work is tracked in `CLINICAL_COPILOT_PRD_READINESS_PLAN.md`.

**Created:** 2026-04-30 (carries between Claude sessions; original session context was getting full)
**Goal:** Auto-opening Co-Pilot drawer **inside** OpenEMR's Medical Record Dashboard, talking to the deployed agent via direct API calls, persisting across the dashboard's tabs (Dashboard, History, Assessments, Report, Documents, Transactions, Issues, Ledger, External Data). The drawer reads the currently-loaded patient from OpenEMR and shows the same chat experience we built for `/demo`.

---

## Context (what's already done)

### Live deployment

Both services are in the same Railway project (`agentforge-openemr`, project id `0957b2d7-0639-4dda-bd79-5119887cbc05`):

| Service | URL | Notes |
|---|---|---|
| `openemr` | https://openemr-production-7eba.up.railway.app | Stage 2 deploy with 52 Synthea patients, 2,126 encounters, 12,238 lab results |
| `mariadb` | (internal) | OpenEMR's DB |
| `Postgres` | (internal) | New: agent audit DB |
| `clinical-copilot` | https://clinical-copilot-production-14c2.up.railway.app | New: FastAPI agent. `/demo` page works, `/demo/chat` returns verified prose |

### Latest commit

`82b926c7a feat(clinical-copilot): two-pane drawer demo UI`

- The "drawer" is currently a standalone page at `/demo` (built to look like a chart-on-left, drawer-on-right layout but it's a parallel page, **not embedded in OpenEMR**)
- This plan replaces that with proper embedding in OpenEMR's actual dashboard

### Agent endpoints available

- `GET /health` — liveness
- `GET /demo` — standalone page (will keep for direct testing; the OpenEMR drawer uses the API endpoints below)
- `GET /demo/panel` — physician 6's panel (real DB read via `copilot_readonly`)
- `GET /demo/patient-record?patient_uuid=...` — chart card data, no LLM
- `POST /demo/chat` — agent run with `{patient_uuid, query, session_id}`. **OAuth bypassed**, hardcoded physician_id=6, synthetic FHIR (DemoSyntheticFHIRClient). Returns `{response, citations, verification_status, gaps, failure_reasons, request_id}`.
- `POST /chat` — real OAuth + real OpenEMR FHIR. **Untested in production.** Requires Bearer token from OpenEMR's OAuth.

### Environment notes

- Local repo: `/Users/jenchartier/openemr/`
- Clinical-copilot subdir: `/Users/jenchartier/openemr/clinical-copilot/`
- Local docker compose: `docker/development-easy/docker-compose.yml` — Docker daemon was DOWN at end of last session, may need to start Docker Desktop before local testing
- OpenAI API key: in `docker/development-easy/.env` as `COPILOT_LLM_API_KEY`, model `gpt-5.2-chat-latest`
- Auto-memory at `~/.claude/projects/-Users-jenchartier-openemr/memory/` has the deployment + project context

---

## Decisions (from user's 2026-04-30 conversation)

| Question | Answer |
|---|---|
| Where does the drawer live? | Medical Record Dashboard (the patient-summary page with the Allergies / Medical Problems / Medications panels). Must persist across the dashboard's top-tab navigation: Dashboard, History, Assessments, Report, Documents, Transactions, Issues, Ledger, External Data |
| Iframe or direct API calls? | **Direct API calls** — drawer JS calls the agent endpoints with `fetch()` |
| Open by default or button? | **Auto-open** when the dashboard loads |
| OAuth? | "Having the auth wired up will be best" — see two-phase plan below |

---

## Two-phase scope

### Phase 1 — drawer works (target: tonight, before early-submission deadline)

Get the drawer functional in OpenEMR's dashboard talking to the agent. Use `/demo/chat` (auth-bypassed) with the **real patient UUID from OpenEMR's session**. This gives a working demo of the complete UX: physician opens a patient in OpenEMR → drawer auto-opens with a co-pilot conversation about that real patient.

**Tradeoff acknowledged:** Phase 1 still routes through the auth-bypassed `/demo/chat`. It uses the real patient UUID but synthetic FHIR data (canned bundles). This is the same posture as the existing `/demo` page — just embedded in OpenEMR instead of standalone.

### Phase 2 — real OAuth + live FHIR (post-submission)

Switch the drawer from `/demo/chat` to `/chat`. Wire either:
- **SMART-on-FHIR EHR launch** — OpenEMR registers the agent as an embedded app; OpenEMR mints a launch token, agent exchanges for an access token via SMART; or
- **OAuth client_credentials** — agent acquires a service-to-service token at startup using a registered OpenEMR API client, drawer passes physician_id as a header

When complete, the drawer's chat is grounded in the deployed OpenEMR's actual FHIR resources (the 52 Synthea patients with 2,126 encounters and 12,238 lab results), not the canned synthetic bundles.

---

## Phase 1 implementation

### Step 1 — find the right OpenEMR template

OpenEMR's patient dashboard:
- Probable file: `interface/patient_file/summary/demographics.php` (the page rendered when you click "Dashboard" on a patient)
- The top tabs (Dashboard, History, Assessments, Report, Documents, Transactions, Issues, Ledger, External Data) are likely separate page loads — each tab a different URL
- We need a shared injection point so the drawer is on **all** of those pages without duplicating code

Most pragmatic approach:
- Find OpenEMR's common patient-summary header/footer template (typically `interface/themes/_main.theme.css` plus a footer include)
- Or find the `interface/patient_file/...` shared frame loader
- Inject a single `<script>` + `<link rel=stylesheet>` + `<div id="copilot-drawer">` block

**To do in next session, step 1:**
```bash
grep -rn "Medical Record Dashboard" interface/ --include="*.php" | head
grep -rn "patient_dashboard" interface/ --include="*.php" | head
ls interface/patient_file/summary/
```

The user's screenshot shows "Medical Record Dashboard - Lucie638 Auer97" as the page header. Use that string to find the template.

### Step 2 — drawer assets (HTML + CSS + JS)

Create new files under `interface/copilot/`:

```
interface/copilot/
├── drawer.css     # drawer styling (slide-in panel, overlay, tabs, etc.)
├── drawer.js      # drawer behavior — opens on load, reads patient context, fetch() agent
└── README.md      # what this is, how it's wired in
```

The drawer's existing standalone version is at `clinical-copilot/app/static/demo.{html,css,js}` — port the relevant parts to PHP-includable HTML + standalone CSS/JS. Strip out:
- `/demo/panel` patient picker (not needed — OpenEMR provides the patient context)
- The two-pane layout (the patient record IS OpenEMR; we only render the drawer)

Keep:
- Quick-action buttons (Pre-visit brief, What's changed, Latest A1C)
- Citation chips
- Verified/blocked badges
- Multi-turn session_id (per OpenEMR session + per patient)

### Step 3 — read the current patient from OpenEMR

OpenEMR's PHP layer exposes the current patient. In any patient-context page:
```php
$pid = $GLOBALS['pid'];        // patient ID (integer)
$pdata = sqlQuery("SELECT uuid FROM patient_data WHERE pid = ?", [$pid]);
$patientUuid = UuidRegistry::uuidToString($pdata['uuid']);
```

Inject these into a `<script>` block in the dashboard template:
```php
<script>
  window.CLINICAL_COPILOT_CONTEXT = {
    patientUuid: <?= json_encode($patientUuid) ?>,
    pid: <?= json_encode($pid) ?>,
    physicianId: <?= json_encode((int)($GLOBALS['authUserID'] ?? 0)) ?>,
    agentBaseUrl: <?= json_encode($GLOBALS['copilot_agent_url'] ?? 'https://clinical-copilot-production-14c2.up.railway.app') ?>
  };
</script>
```

`drawer.js` reads `window.CLINICAL_COPILOT_CONTEXT` at boot.

### Step 4 — CORS on the agent

OpenEMR runs at `openemr-production-7eba.up.railway.app`; agent at `clinical-copilot-production-14c2.up.railway.app`. Direct fetch() will be blocked by CORS unless the agent allows the OpenEMR origin.

Add to `clinical-copilot/app/main.py`:
```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://openemr-production-7eba.up.railway.app",
        "http://localhost:8300",  # local docker compose
        "https://localhost:9300",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)
```

### Step 5 — drawer ↔ agent wiring

`drawer.js` calls (Phase 1, auth-bypassed):
```js
const ctx = window.CLINICAL_COPILOT_CONTEXT;

// chart card (left side of the agent's drawer body)
const record = await fetch(`${ctx.agentBaseUrl}/demo/patient-record?patient_uuid=${ctx.patientUuid}`).then(r => r.json());

// chat
const reply = await fetch(`${ctx.agentBaseUrl}/demo/chat`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    patient_uuid: ctx.patientUuid,
    query: query,
    session_id: `${ctx.pid}:${todayInOpenemrTz}`,  // session per patient per day
  }),
}).then(r => r.json());
```

### Step 6 — auto-open drawer

CSS: drawer fixed-positioned right side, ~480px wide, full height, slides in from right. On page load, `drawer.js` adds the `open` class.

```css
#copilot-drawer {
  position: fixed;
  top: 0; right: 0; bottom: 0;
  width: 480px;
  transform: translateX(100%);
  transition: transform 0.2s ease-out;
  z-index: 9999;
  background: white;
  border-left: 1px solid #d8dde4;
  box-shadow: -2px 0 8px rgba(0,0,0,0.06);
}
#copilot-drawer.open { transform: translateX(0); }
```

Toggle button in OpenEMR's header (or a floating button at top-right of the dashboard) to open/close.

### Step 7 — deploy

OpenEMR side:
```bash
cd /Users/jenchartier/openemr
git add interface/copilot/ interface/patient_file/summary/<the-modified-template>.php
git commit -m "feat(copilot): drawer integration on patient dashboard"

# Deploy OpenEMR to Railway
cd /Users/jenchartier/openemr  # railway link should already be at openemr service
railway service openemr
railway up --detach --path-as-root .
```

(Note: OpenEMR's Railway image is built from the OpenEMR source tree. The deploy will rebuild + restart the openemr service. MariaDB data persists on volume.)

Clinical-copilot side (CORS change):
```bash
cd /Users/jenchartier/openemr/clinical-copilot
railway service clinical-copilot
railway up --detach --path-as-root .
```

### Step 8 — smoke test on live

1. Log in to https://openemr-production-7eba.up.railway.app as `physician` / `physician`
2. Open any patient (e.g., the patient dashboard from a calendar entry, or via Patient Finder)
3. Drawer auto-opens on the right
4. Drawer header shows the patient name from OpenEMR
5. Click "Pre-visit brief" → verified prose summary appears in 3-5s
6. Switch to History tab → drawer persists, conversation continues
7. Switch back to Dashboard → drawer state intact (multi-turn checkpointer keeps the session)

---

## Verification gates

- [ ] OpenEMR redeploy succeeds (`railway logs --service openemr`)
- [ ] Clinical-copilot redeploy succeeds with CORS middleware
- [ ] Drawer is visible on the patient dashboard
- [ ] Drawer auto-opens
- [ ] Drawer reads the current patient's name + UUID
- [ ] "Pre-visit brief" returns a verified envelope
- [ ] Drawer persists across the dashboard tabs (Dashboard, History, Assessments)
- [ ] Multi-turn works (follow-up question references prior context)
- [ ] CORS errors are absent in browser devtools
- [ ] Audit row lands in Railway Postgres for each turn

---

## Phase 2 — OAuth wiring (post-submission)

Two viable paths, listed in increasing fidelity:

### Option A: client_credentials grant
- Register an API client in OpenEMR admin → `/oauth2/default/register`
- Agent acquires a service token at startup, refreshes on expiry
- Drawer passes `X-Physician-Id` header; agent trusts this header for the demo bypass scope
- Agent's `/chat` endpoint replaces the auth_middleware introspection with a check against the agent's own service token

Smaller lift (~1-2 hours). Less authentic but unblocks live FHIR.

### Option B: SMART-on-FHIR EHR launch
- OpenEMR registers the agent as a SMART app
- When physician opens the dashboard, OpenEMR mints a launch token, redirects (or POSTs) to the agent's `/launch` endpoint
- Agent uses the launch token to fetch a SMART access token from OpenEMR's `/oauth2/default/token`
- Agent stores the token in a session, `drawer.js` includes the session cookie or token on every request
- `/chat` validates the SMART token via introspection (already implemented)

Larger lift (~4-6 hours). Authentic, matches real EHR-vendor patterns.

**Recommendation:** Phase 1 ships tonight on `/demo/chat`. Phase 2 picks Option A (client_credentials) post-submission to demo "real FHIR data" without the full SMART implementation. Option B is the right destination for a production deploy.

---

## Files this plan will touch

### OpenEMR side (PHP)
- `interface/patient_file/summary/<dashboard-template>.php` (TBD — find in step 1)
- New: `interface/copilot/drawer.css`
- New: `interface/copilot/drawer.js`
- New: `interface/copilot/README.md`
- Possibly: a globals entry in `library/globals.inc.php` for `copilot_agent_url`

### Clinical-copilot side (Python)
- `clinical-copilot/app/main.py` — add CORS middleware

### Repo-level
- This plan file (`OPENEMR_INTEGRATION_PLAN.md`) — mark each step done as we go
- `BUILD_PLAN.md` — note the integration as a post-G follow-up

### Out of scope for Phase 1
- Anything in `clinical-copilot/app/agents/` — the agent itself doesn't change
- The eval suite — same code paths, same coverage
- The `/demo` standalone page — keep as-is for direct testing without OpenEMR

---

## Carry-forward state for next session

When picking this up in a fresh Claude session, start with:

```bash
cd /Users/jenchartier/openemr
git log --oneline -3                    # confirm 82b926c7a is HEAD
git status                              # should be clean
docker info 2>&1 | head -3              # is Docker daemon running for local testing?
railway whoami                          # confirm Railway login
```

Then read this plan top-to-bottom and start at Phase 1, Step 1. The auto-memory has the Railway creds path + project IDs.

---

## Tasks

(Recreate in the next session via TaskCreate; tasks don't carry across sessions.)

1. Find OpenEMR template hosting the Medical Record Dashboard
2. Build `interface/copilot/drawer.{css,js}` (standalone, no PHP includes)
3. Inject `<script>` + drawer container into the template
4. Add CORS middleware to clinical-copilot
5. Redeploy clinical-copilot (CORS)
6. Redeploy openemr (drawer)
7. Smoke test the live drawer on the deployed OpenEMR
8. Verify all 9 verification gates above
9. Commit + push
