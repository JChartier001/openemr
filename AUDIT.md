# AUDIT.md — OpenEMR System Audit

## Summary (~500 words)

This audit examines the OpenEMR development-easy Docker deployment — a seven-container stack running OpenEMR (flex image) on PHP/Apache, MariaDB 11.8.6, phpMyAdmin, CouchDB 3.5.1, OpenLDAP, Selenium, and Mailpit. The audit was conducted against a locally running instance with the FHIR R4 API confirmed active on port 9300 (HTTPS) and port 8300 (HTTP), loaded with sample data and 50 Synthea-generated patient histories.

The most critical security finding is **excessive port exposure combined with hardcoded default credentials**. MariaDB (port 8320), phpMyAdmin (port 8310), and CouchDB (ports 5984/6984) are all exposed to the host network with default passwords hardcoded in the docker-compose.yml: MariaDB root is `root`, OpenEMR database user is `openemr`/`openemr`, CouchDB is `admin`/`password`, and the OpenEMR admin login is `admin`/`pass`. phpMyAdmin on port 8310 with root password `root` gives anyone who discovers the port full read/write access to every patient record, bypassing all of OpenEMR's access controls. The Railway production deployment already addresses this — credentials are generated and stored as environment variables, and phpMyAdmin is not deployed.

The second critical finding is **simultaneous HTTP/HTTPS exposure** with SSL private keys committed to the repository.

The FHIR R4 API is well-implemented: FHIR 4.0.1 with US Core profiles (3.1.1, 7.0.0, 8.0.0), SMART-on-FHIR OAuth2, and 30+ resource types. The API correctly rejects unauthenticated and invalid-token requests. However, several resources allow write operations (Patient, Practitioner, DocumentReference). The agent must request explicit user-level read scopes (`user/Observation.read`, etc.) — not patient-context scopes and not wildcards.

Three authorization findings shape the agent architecture. First, the FHIR Group resource requires admin-level ACL permissions, making it unsuitable for a physician-authenticated agent. Panel management uses `patient_data.providerID` via a restricted read-only MySQL user. Second, the FHIR Appointment resource does not support search by provider/actor, so today's appointment schedule is retrieved via direct query on `openemr_postcalendar_events` — also through the read-only user. Third, the OAuth `fhirUser` Practitioner UUID must be mapped to OpenEMR `users.id`, so the read-only user also needs limited access to `users(id, uuid, username, active)`. These are the workflow tables the agent can access directly.

A key medication mapping finding: OpenEMR's `PrescriptionService.php` maps prescriptions with `active=1` and an `end_date` to FHIR status `completed`. For this project, the agent does not add direct prescription-table access to work around that mapping. The default medication tool uses FHIR only: `MedicationRequest?patient=...&status=active`.

Authenticated FHIR calls measured against the deployed Railway URL average ~0.6 s per clinical resource (0.49 s `DocumentReference` to 0.74 s `Patient`). A 6–8-call pre-visit summary hits 3.5–5 s sequentially — exactly at budget — so parallel fetch is required, not optional.

For data quality, Synthea-generated histories provide realistic longitudinal outpatient data: ~12,200 lab results, ~2,100 encounters, ~1,560 conditions, ~270 prescriptions across 52 patients. Vitals are sparse (~50 records). Several FHIR-level behaviors (referenceRange population, LOINC code consistency, appointment data, DocumentReference content) remain to be verified during development.

OpenEMR logs FHIR API access via the `api_log` table and `ApiResponseLoggerListener` (enabled by default). These logs do not capture LLM reasoning, verification outcomes, token costs, or agent authorization decisions. The agent's PostgreSQL audit database addresses these gaps. Braintrust provides developer observability with BrainStore, a purpose-built database for AI traces that handles the write volumes production deployments generate. The audit DB is the HIPAA compliance system of record; Braintrust is the developer tool.

---

## 1. Security Audit

### 1.1 Default Credentials — CRITICAL

All services use hardcoded defaults in `docker/development-easy/docker-compose.yml`:

| Service        | Credential                      | Default Value         |
| -------------- | ------------------------------- | --------------------- |
| MariaDB (root) | MYSQL_ROOT_PASSWORD             | `root`                |
| MariaDB (app)  | MYSQL_USER / MYSQL_PASS         | `openemr` / `openemr` |
| OpenEMR admin  | OE_USER / OE_PASS               | `admin` / `pass`      |
| CouchDB        | COUCHDB_USER / COUCHDB_PASSWORD | `admin` / `password`  |
| SMTP           | SMTP_USER / SMTP_PASS           | `openemr` / `openemr` |
| Selenium VNC   | SE_VNC_PASSWORD                 | `openemr123`          |

Committed to version control. Railway deployment uses generated credentials — correct approach.

### 1.2 Port Exposure — CRITICAL

| Service         | Port      | Risk                     |
| --------------- | --------- | ------------------------ |
| OpenEMR (HTTPS) | 9300      | Acceptable               |
| OpenEMR (HTTP)  | 8300      | High — PHI in plaintext  |
| MariaDB         | 8320      | Critical — root/root     |
| phpMyAdmin      | 8310      | Critical — full DB admin |
| CouchDB         | 5984/6984 | High — default creds     |
| Selenium        | 4444/7900 | Low — unnecessary        |
| Mailpit         | 1025/8025 | Low — may capture PHI    |

**Production:** Remove phpMyAdmin, close DB ports, remove Selenium/Mailpit, disable HTTP, replace certs.

### 1.3 SSL/TLS — HIGH

Private keys in repository files. Use Let's Encrypt in production. Railway uses edge TLS.

### 1.4 FHIR API Authentication — POSITIVE

OAuth2 correctly enforced. Unauthenticated and invalid-token requests rejected.

### 1.5 OAuth Configuration — MEDIUM

`oauth_password_grant: 3` (enabled, discouraged in production). `rest_system_scopes_api: 1` (system scopes enabled — agent should use user-level only).

### 1.6 FHIR Write Operations — MEDIUM

Patient, Organization, Practitioner, DocumentReference support writes. Agent must use explicit user-level read scopes per resource.

### 1.7 FHIR Group ACL — MEDIUM

Requires `admin/users` ACL. Confirmed in `apis/routes/_rest_routes_fhir_r4_us_core_3_1_0.inc.php` (Group routes call `RestConfig::request_authorization_check($request, "admin", "users")`). Agent uses `providerID` via read-only MySQL user instead.

### 1.8 FHIR Appointment Provider Search — MEDIUM

No provider search supported. `FhirAppointmentService::loadSearchParameters()` (`src/Services/FHIR/FhirAppointmentService.php:66-74`) defines only `patient`, `_id`, `date`, `_lastUpdated` — neither `actor` nor `practitioner` is queryable. Agent queries `openemr_postcalendar_events` directly via read-only user.

### 1.9 SQL Injection Pattern Scan — POSITIVE (with one note)

Scanned 1,597 legacy PHP files (`library/`, `interface/`):

| Pattern | Count |
| --- | --- |
| Direct `$_GET`/`$_POST`/`$_REQUEST` interpolated into `sqlStatement`/`sqlQuery`/`mysql_query` strings | **0** |
| Raw `mysql_query` / `mysqli_query` (bypasses wrappers) | 3 — all guarded (`Installer.class.php:2274` is install-only; the two `eRxStore.php` references are docblock comments) |
| Files using `add_escape_custom()` defensively | 33 |
| `eval` / `exec` / `system` / `shell_exec` / `passthru` / `popen` | 39 — most in Smarty template internals; user-input shell calls are wrapped in `escapeshellarg()` (e.g. `interface/fax/faxq.php:35,55`) |

One residual concern: `library/smarty_legacy/smarty/plugins/function.math.php:95` evals a math expression assembled from template variables. Smarty templates in OpenEMR are author-controlled (not user-supplied), so this is reachable only if a malicious template is deployed — but it should be removed during the legacy-Smarty deprecation. **Verdict for the agent build:** the FHIR API surface is the right trust boundary; legacy interface/ pages are not attack vectors the agent exposes.

### 1.10 Session Cookie Flags on Deployed URL — MEDIUM

Captured from `Set-Cookie` on <https://openemr-production-7eba.up.railway.app/interface/login/login.php?site=default>:

| Cookie | Flags | Issue |
| --- | --- | --- |
| `App=OpenEMR` | `HttpOnly; SameSite=strict` | None — long-lived UI cookie |
| `OpenEMR=<sessid>` | `SameSite=Strict` | **Missing `HttpOnly` and `Secure`.** Session ID is accessible to any JS that runs in the page (XSS exfiltration risk) and could be sent over plaintext HTTP if the browser ever resolves a non-HTTPS URL on the same domain. |

HSTS preload + X-Frame-Options DENY + CSP `frame-ancestors 'none'` are all set at the Railway edge, which mitigates the impact, but the cookie itself should still carry both flags. Fix is one PHP line in OpenEMR's session bootstrap (`session_set_cookie_params(...)` in `interface/globals.php` or equivalent). Tracked as a remediation item for the agent's session integration.

---

## 2. Performance Audit

### 2.1 Measured Latency (Deployed Railway URL)

Authenticated FHIR calls as the `physician` user, OAuth2 password grant, 5 runs each against <https://openemr-production-7eba.up.railway.app/apis/default/fhir>:

| Endpoint | Median (s) | Min | Max |
| --- | --- | --- | --- |
| `metadata` (CapabilityStatement) | 2.40 | 2.29 | 2.57 |
| `Patient` (full bundle, 52 patients) | 0.74 | 0.69 | 0.94 |
| `Observation?patient=…` | 0.71 | 0.66 | 1.42 |
| `MedicationRequest?patient=…` | 0.62 | 0.59 | 0.69 |
| `MedicationRequest?…&status=active` | 0.70 | 0.64 | 0.80 |
| `MedicationRequest?…&status=completed` | 0.51 | 0.50 | 0.65 |
| `AllergyIntolerance?patient=…` | 0.54 | 0.51 | 0.68 |
| `Condition?patient=…` | 0.60 | 0.55 | 0.63 |
| `Encounter?patient=…` | 0.56 | 0.50 | 0.73 |
| `DocumentReference?patient=…` | 0.49 | 0.46 | 0.53 |

**Clinical-resource calls average ~0.6 s.** Numbers include Railway US-East edge round-trip from the local dev machine; the production agent will live in the same Railway project and reach OpenEMR over the private network, so its real call latency will be lower (estimated 100–300 ms based on the gap between edge and intra-region calls).

### 2.2 Use-Case Budget Analysis

| Use Case          | FHIR Calls | Sequential | Parallel (agent in-region) | Budget |
| ----------------- | ---------- | ---------- | --------------------------- | ------ |
| Pre-visit summary | 6–8        | **3.5–5 s** | ~0.8 s + LLM time          | 3–5 s |
| In-visit lookup   | 1–3        | 0.5–1.8 s  | ~0.5 s + LLM time          | 2–3 s |
| Med/allergy check | 1–2        | 0.5–1.2 s  | ~0.5 s + LLM time          | 2–3 s |

Sequential calls hit the budget exactly — there is no headroom for LLM reasoning. **Parallel `fetch` of the 6–8 pre-visit endpoints is required**, not optional, and is the dominant performance-architecture decision.

### 2.3 Database

MariaDB 11.8.6, `utf8mb4`, SSL enabled (`have_ssl=YES`). No caching layer (Redis variant of dev compose exists but is not deployed). Single-patient PCP queries impose lower load than the multi-patient panel scenarios that may come later.

---

## 3. Architecture Audit

### 3.1 Data Storage

| Data Type            | Table                                  |
| -------------------- | -------------------------------------- |
| Patient demographics | `patient_data` (includes `providerID`) |
| Appointments         | `openemr_postcalendar_events`          |
| Encounters           | `form_encounter`                       |
| Lab results          | `procedure_result` / `procedure_order` |
| Medications          | `prescriptions`                        |
| Allergies/Diagnoses  | `lists`                                |
| Clinical notes       | Various `form_*` tables                |

### 3.2 FHIR API

FHIR 4.0.1, US Core profiles, 30+ resource types. Integration point: FHIR over internal Docker network, OAuth2 confidential client.

### 3.3 Medication Status Mapping

`src/Services/PrescriptionService.php:181` — verified:

```sql
WHEN prescriptions.end_date IS NOT NULL AND prescriptions.active = '1' THEN 'completed'
```

`active=1` with no end_date → FHIR `active`. `active=1` *with* end_date → FHIR `completed`. `active=0` → FHIR `stopped`.

**Agent response:** Keep medication retrieval FHIR-only:

- Default medication list: `MedicationRequest?patient={patient_id}&status=active`
- Completed or stopped MedicationRequests are excluded from the default active-medication view
- Historical/completed medications can be fetched only when explicitly requested

### 3.4 Patient-Provider Assignment

`providerID` = primary PCP. Supplemented by today's schedule (`pc_aid`). FHIR Group requires admin ACL — not usable by physician-authenticated agent. OAuth `fhirUser` returns a Practitioner UUID; the agent must resolve that UUID to `users.id` before comparing against `providerID` or `pc_aid`.

---

## 4. Data Quality Audit

### 4.1 Measured Counts

| Table              | Count   | Assessment                               |
| ------------------ | ------- | ---------------------------------------- |
| `patient_data`     | ~52     | Adequate                                 |
| `form_encounter`   | ~2,100  | Strong longitudinal history              |
| `lists` (problems) | ~1,560  | Chronic conditions well-represented      |
| `prescriptions`    | ~270    | Present — verify active/completed status |
| `procedure_result` | ~12,200 | Strong — supports lab trending           |
| `form_vitals`      | ~50     | Sparse — may need supplementation        |

### 4.2 Data Quality Acceptance Criteria

Before implementation, sample at least 5 Synthea patients and record pass/fail evidence for:

| Check | Pass Criteria |
| ----- | ------------- |
| Appointment data | Today's appointment exists with `pc_aid`, `pc_pid`, `pc_startTime`, `pc_hometext`, and usable `pc_apptstatus`; otherwise eval patients need manual appointments |
| DocumentReference note content | Meaningful note text is retrievable, or fallback Encounter/Condition/Procedure fields are available |
| MedicationRequest status mapping | Expected active and completed statuses appear through FHIR for sampled prescription records |
| Active medication FHIR query | Sampled medication records expose active medications through `MedicationRequest?status=active` |
| LOINC/code consistency | A1C and creatinine Observations include usable codes and timestamps for trend lookup |
| Vital signs volume | Recent vitals exist for sampled patients, or eval patients need manual vitals |

---

## 5. Compliance & Regulatory Audit

### 5.1 PHI Exposure (Dev)

phpMyAdmin + default creds, MariaDB exposed, CouchDB exposed, HTTP unencrypted, SSL keys in repo.

### 5.2 Audit Logging

OpenEMR: UI audit log + `api_log` table (FHIR calls logged by default). **Gaps:** No LLM reasoning, verification outcomes, token costs, or agent authorization decisions. Resolution: agent PostgreSQL audit database + Braintrust.

### 5.3 BAA / Retention / Breach

Per project requirements, BAAs are treated as in place with all LLM and observability providers. 6-year retention for audit data. No breach detection in dev — audit DB provides forensic data for scope assessment.

### 5.4 Encryption-at-Rest

| Layer | Status |
| --- | --- |
| Railway volume (mariadb-volume, openemr-volume) | ✅ AES-256 at rest (Railway platform default) |
| MariaDB tablespace (`innodb_encrypt_tables`) | OFF — relies on volume-layer encryption |
| MariaDB transport (`have_ssl`) | YES — TLS available between openemr↔mariadb |
| OpenEMR field-level (`CryptoGen::encryptStandard`) | Used for: OAuth2 keys (`src/Common/Auth/OAuth2KeyConfig.php:242-243`), MFA secrets (`MfaUtils.php:162`), one-time auth tokens (`OneTimeAuth.php:92,103`), payment-processing audit blobs (`PaymentProcessing.php:27,50`), `users_secure` legacy auth state (`AuthGlobal.php:52`) |
| Bulk patient demographics, encounters, lab results | Not application-encrypted; protected by Railway volume + access controls |

**Implication for the agent:** the agent does not need to handle decryption of bulk clinical data (the FHIR API returns plaintext after authorization); it must never log raw `users_secure`, `keys`, or `mfa_secrets` rows even if they pass through.

### 5.5 HIPAA Security Rule Cross-Reference

The following maps each audit finding to its governing Security Rule provision and current compliance posture. Dev-only exposures are treated as non-applicable to the production trust boundary; gaps in agent-layer auditing and backups are tracked for remediation before any non-synthetic data is introduced.

| # | Finding | Citation(s) | Status |
|---|---------|-------------|--------|
| 1 | Hardcoded dev credentials (`MARIADB_ROOT_PASSWORD`, `OE_PASS`) | §164.308(a)(5)(ii)(D) Password Management; §164.312(a)(1) Access Control; §164.312(a)(2)(i) Unique User Identification | ⚠️ Partial / Compensating Control — dev-only; production uses Railway-injected secrets |
| 2 | Exposed dev ports (MariaDB 8320, phpMyAdmin 8310, CouchDB 5984/6984) | §164.308(a)(4)(ii)(B) Access Authorization; §164.312(a)(1) Access Control; §164.312(e)(1) Transmission Security | ⚠️ Partial — dev-only; production network surface limited to Railway edge |
| 3 | Simultaneous HTTP + HTTPS with checked-in self-signed cert | §164.312(e)(1) Transmission Security; §164.312(e)(2)(ii) Encryption (transmission); §164.312(c)(1) Integrity | ⚠️ Partial — dev-only; production terminates TLS at Railway edge with managed certs |
| 4 | `api_log` captures FHIR/OAuth2 access but not LLM reasoning, verification, costs, or agent authorization decisions | §164.312(b) Audit Controls; §164.308(a)(1)(ii)(D) Information System Activity Review; §164.308(a)(6)(ii) Response and Reporting | ❌ Gap — remediated by the planned PostgreSQL agent audit DB |
| 5 | Split-key CryptoGen encryption (`keys` table + `sites/` filesystem) | §164.312(a)(2)(iv) Encryption and Decryption; §164.312(c)(1) Integrity; §164.308(a)(4)(ii)(B) Access Authorization | ✅ Compliant — key separation satisfies the addressable encryption specification |
| 6 | MariaDB tablespace not app-encrypted; relies on Railway AES-256 volume encryption | §164.312(a)(2)(iv) Encryption and Decryption; §164.310(d)(1) Device and Media Controls; §164.310(d)(2)(iv) Data Backup and Storage | ⚠️ Partial — infrastructure-layer encryption is an acceptable addressable implementation |
| 7 | No real BAAs with LLM providers; project operates "as if" BAA in place; Synthea-only data | §164.308(b)(1) Business Associate Contracts; §164.314(a)(1) Organizational Requirements | 📋 Out of scope (BAA-handled) — synthetic data only; real BAAs required before any PHI ingress |
| 8 | 6-year retention for agent audit DB | §164.316(b)(2)(i) Time Limit; §164.316(b)(1) Documentation; §164.312(b) Audit Controls | ✅ Compliant — retention window matches the regulatory minimum |
| 9 | No automated Railway backups; manual `mysqldump` only | §164.308(a)(7)(ii)(A) Data Backup Plan; §164.308(a)(7)(ii)(B) Disaster Recovery Plan; §164.310(d)(2)(iv) Data Backup and Storage | ❌ Gap — automated backup schedule and tested restore required |
| 10 | No breach/anomaly detection in dev; agent audit DB intended as forensic trail | §164.308(a)(1)(ii)(D); §164.308(a)(6)(i) Security Incident Procedures; §164.308(a)(6)(ii); §164.312(b) Audit Controls | ❌ Gap — detection rules and alerting to be built atop the agent audit DB |

**Status legend:** ✅ Compliant · ⚠️ Partial / Compensating Control · ❌ Gap · 📋 Out of scope (BAA-handled)

---

## Appendix: How the Audit Changes the AI Integration Plan

1. **User-level read scopes, per-resource** — FHIR write operations led to explicit `user/Observation.read` scopes, not wildcards or patient-context.

2. **Two-source authorization** — FHIR Group needs admin ACL, FHIR Appointment lacks provider search. Read-only MySQL user for `users`, `providerID`, and `postcalendar_events` supports identity, panel, and schedule checks.

3. **Medication retrieval stays on FHIR** — PrescriptionService mapping can make FHIR MedicationRequest status imperfect, but the agent avoids adding clinical-table SQL. The default medication tool returns `MedicationRequest?status=active`.

4. **LangChain for LLM agnosticism** — Hospital chooses the LLM. LangChain makes the provider interchangeable. Same tools, same verification, different model.

5. **Braintrust for production-scale observability** — At thousands of physicians generating millions of traces, the observability layer needs a database designed for high-volume AI trace data. Braintrust's BrainStore uses object storage with a write-ahead log architecture purpose-built for this workload.

6. **Agent-owned audit database fills real gaps** — OpenEMR logs FHIR access but not LLM reasoning, verification outcomes, or agent authorization. PostgreSQL database with encrypted fallback queue provides complete HIPAA coverage.

7. **Data presentation without clinical interpretation** — The agent presents values, dates, and trends. It does not flag, interpret, or characterize clinical significance. The physician is the expert.
