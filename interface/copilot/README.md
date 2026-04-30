# Clinical Co-Pilot drawer

Slide-in drawer embedded into OpenEMR's Medical Record Dashboard
(`interface/patient_file/summary/demographics.php`). Reads the
currently-loaded patient's UUID from OpenEMR's session and chats with
the deployed clinical-copilot agent at
`https://clinical-copilot-production-14c2.up.railway.app` via
`fetch()`.

## Files

- `drawer.css` — drawer styling (slide-in panel, badges, citation chips)
- `drawer.js` — drawer behavior (auto-open, multi-turn chat, quick actions)

## How it's wired

`demographics.php` injects:

1. `<link rel="stylesheet" href="../../copilot/drawer.css">`
2. `<div id="copilot-drawer">…</div>` markup
3. `<button id="copilot-toggle">` floating tab
4. `<script>window.CLINICAL_COPILOT_CONTEXT = {…}</script>` with
   `patientUuid`, `pid`, `physicianId`, `agentBaseUrl`
5. `<script src="../../copilot/drawer.js"></script>`

Phase 1 routes through `/demo/chat` (auth-bypassed) using the real
patient UUID from OpenEMR. Phase 2 will switch to `/chat` with real
OAuth + live FHIR.

The agent base URL is sourced from the `copilot_agent_url` global
(falls back to the production Railway URL). To override locally, set
`copilot_agent_url` in `library/globals.inc.php` or via the OpenEMR
admin globals page.
