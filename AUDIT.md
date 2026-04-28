# AUDIT.md — OpenEMR System Audit

## Summary (~500 words)

This audit examines the OpenEMR development-easy Docker deployment — a seven-container stack running OpenEMR (flex image) on PHP/Apache, MariaDB 11.8.6, phpMyAdmin, CouchDB 3.5.1, OpenLDAP, Selenium, and Mailpit. The audit was conducted against a locally running instance with the FHIR R4 API confirmed active on port 9300 (HTTPS) and port 8300 (HTTP).

The most critical security finding is **excessive port exposure combined with hardcoded default credentials**. The development deployment exposes MariaDB (port 8320), phpMyAdmin (port 8310), and CouchDB (ports 5984/6984) to the host network — and every one of these services uses default credentials hardcoded in the docker-compose.yml: MariaDB root password is `root`, the OpenEMR database user is `openemr`/`openemr`, CouchDB is `admin`/`password`, and the OpenEMR admin login is `admin`/`pass`. In a publicly accessible deployment, anyone who finds the phpMyAdmin port has full read/write access to every patient record using known default credentials, bypassing all of OpenEMR's access controls entirely. This is a direct, unauthenticated PHI exposure vector.

The second critical finding is that **both HTTP (8300) and HTTPS (9300) are exposed simultaneously**. PHI could be transmitted in plaintext if any client connects on the HTTP port. The HTTPS endpoint uses a self-signed certificate with SSL key files mounted from the repository, meaning the private keys are committed to version control — a significant key management risk for production.

On the positive side, the **FHIR R4 API is well-implemented**. The CapabilityStatement confirms FHIR 4.0.1 compliance with US Core profiles (3.1.1, 7.0.0, 8.0.0), SMART-on-FHIR OAuth2 security, and over 30 resource types including everything the Clinical Co-Pilot needs. The API correctly rejects both unauthenticated and invalid-token requests. However, several resources (Patient, Practitioner, Organization, DocumentReference) allow write operations — write protection depends entirely on OAuth2 scope restrictions, not endpoint-level enforcement.

A notable configuration finding is that **OAuth password grant is enabled** (`oauth_password_grant: 3`). This grants flow allows direct username/password authentication without the standard OAuth2 authorization code flow, which simplifies development but weakens the security model. The system scopes API is also enabled (`rest_system_scopes_api: 1`), which provides broader access than user-level scopes.

For performance, the FHIR metadata endpoint returned 35KB in approximately 400ms. The pre-rounding summary requires 40-70 FHIR calls; sequential execution would take 16-28 seconds, exceeding the 10-15 second latency budget. Parallel execution and possible Redis caching (a Redis variant of the dev environment exists) are necessary to meet the target.

For the architecture, the system is well-organized for agent integration. The FHIR API translates internal MariaDB tables into standards-compliant resources. Patient-provider assignment is tracked via `providerID` in the `patient_data` table, and the FHIR Group resource supports bulk export by practitioner — both usable for panel management. The internal Docker network provides low-latency FHIR access without traversing the public internet. The agent will be added as an additional service in the same Docker Compose stack.

From a compliance perspective, the development setup has no HIPAA audit logging for FHIR API access, no data retention configuration, no encryption at rest for MariaDB, and SSL certificates committed to version control. OpenEMR includes a basic audit log for UI actions, but it does not capture agent-initiated FHIR calls, LLM token usage, or verification outcomes. The agent-owned PostgreSQL audit database addresses these gaps. Sending PHI to OpenAI requires a BAA, and the architecture ensures PHI is never logged to external cloud services without safeguards.

---

## 1. Security Audit

### 1.1 Default Credentials — CRITICAL

All services in the development-easy deployment use hardcoded default credentials in `docker-compose.yml`:

| Service        | Credential                      | Default Value         | Risk                              |
| -------------- | ------------------------------- | --------------------- | --------------------------------- |
| MariaDB (root) | MYSQL_ROOT_PASSWORD             | `root`                | Full database admin access        |
| MariaDB (app)  | MYSQL_USER / MYSQL_PASS         | `openemr` / `openemr` | Application-level database access |
| OpenEMR admin  | OE_USER / OE_PASS               | `admin` / `pass`      | Full EHR admin access             |
| CouchDB        | COUCHDB_USER / COUCHDB_PASSWORD | `admin` / `password`  | Document store admin access       |
| CouchDB (app)  | couchdb_user / couchdb_pass     | `admin` / `password`  | Application-level document access |
| SMTP           | SMTP_USER / SMTP_PASS           | `openemr` / `openemr` | Email service access              |
| Selenium VNC   | SE_VNC_PASSWORD                 | `openemr123`          | Browser automation viewer         |

These credentials are not just defaults — they are committed to version control in the `docker-compose.yml` file. Anyone with access to the repository knows every password in the system.

**Recommendations:**

- All credentials must be moved to `.env.prod` (not committed to the repo, added to `.gitignore`)
- Use strong, unique passwords for each service
- MariaDB root password must be changed immediately before public deployment
- OpenEMR admin password must be changed on first login

### 1.2 Port Exposure — CRITICAL

| Service         | Port      | Risk Level | Finding                                                         |
| --------------- | --------- | ---------- | --------------------------------------------------------------- |
| OpenEMR (HTTPS) | 9300      | Acceptable | Primary endpoint, TLS encrypted                                 |
| OpenEMR (HTTP)  | 8300      | High       | Unencrypted, PHI in plaintext                                   |
| MariaDB         | 8320      | Critical   | Direct database access with known default password `root`       |
| phpMyAdmin      | 8310      | Critical   | Full database admin UI, no additional auth, default credentials |
| CouchDB         | 5984/6984 | High       | Document store exposed, default credentials `admin`/`password`  |
| Selenium        | 4444/7900 | Low        | Testing tool, unnecessary attack surface                        |
| Mailpit         | 1025/8025 | Low        | Email testing, may capture PHI in test emails                   |

**Combined risk:** phpMyAdmin on port 8310 + MariaDB root password `root` = anyone who discovers the port has full read/write access to every patient record, every medication, every clinical note — completely bypassing OpenEMR's authentication, ACLs, and audit logging. This is the single highest-risk finding in this audit.

**Recommendations for production:**

- Remove phpMyAdmin service entirely
- Remove MariaDB port mapping (keep internal to Docker network)
- Remove CouchDB external ports
- Remove Selenium and Mailpit services
- Disable or redirect HTTP to HTTPS
- Replace self-signed certificate with valid TLS certificate (Let's Encrypt)

### 1.3 SSL/TLS Certificate Management — HIGH

SSL certificates and private keys are mounted from the repository:

```
../library/sql-ssl-certs-keys/easy/ca.pem
../library/sql-ssl-certs-keys/easy/server-cert.pem
../library/sql-ssl-certs-keys/easy/server-key.pem
../library/couchdb-config-ssl-cert-keys/easy/ca.pem
../library/couchdb-config-ssl-cert-keys/easy/server-cert.pem
../library/couchdb-config-ssl-cert-keys/easy/server-key.pem
```

Private keys committed to version control are effectively public. Any fork of the repository has the same keys.

**Recommendation:** Generate unique SSL certificates per deployment. In production, use Let's Encrypt with auto-renewal via a reverse proxy (nginx/Caddy).

### 1.4 FHIR API Authentication — POSITIVE

The FHIR API correctly enforces OAuth2 authentication:

- **Unauthenticated request:** Rejected with `"The resource owner or authorization server denied the request."`
- **Invalid token:** Rejected with the same error message
- **SMART-on-FHIR capabilities:** launch-ehr, launch-standalone, context-ehr-patient, context-standalone-patient, sso-openid-connect, client-confidential-symmetric, client-public, permission-user, permission-patient, permission-offline

This is a strong foundation for the Clinical Co-Pilot's authentication flow.

### 1.5 OAuth Configuration — MEDIUM

Two configuration settings warrant attention:

- `oauth_password_grant: 3` — Enables the OAuth2 password grant flow, which allows direct username/password authentication without the authorization code flow. Simplifies development but is discouraged in production OAuth2 implementations (RFC 6749 Section 10.7).
- `rest_system_scopes_api: 1` — Enables system-level scopes that provide broader access than user-level scopes. The Clinical Co-Pilot should use user-level scopes only to enforce physician-specific access.

### 1.6 FHIR Write Operations — MEDIUM

Several FHIR resources accept write operations:

| Resource          | Write Interactions |
| ----------------- | ------------------ |
| Patient           | create, update     |
| Organization      | create, update     |
| Practitioner      | create, update     |
| DocumentReference | create             |

Write protection relies entirely on OAuth2 scope restrictions, not endpoint-level enforcement. The Clinical Co-Pilot must register as a confidential client with read-only scopes (`*.read`). This must be verified at the OAuth2 client registration level.

---

## 2. Performance Audit

### 2.1 FHIR API Latency

The FHIR CapabilityStatement (metadata endpoint) returned 35,811 bytes in approximately 400ms. This unauthenticated metadata call represents baseline FHIR API overhead.

**Impact on Clinical Co-Pilot latency:**

| Use Case                           | Est. FHIR Calls | Sequential Time | Parallel Time (est.) | Budget        |
| ---------------------------------- | --------------- | --------------- | -------------------- | ------------- |
| Pre-rounding summary (12 patients) | 40-70           | 16-28 seconds   | 3-6 seconds          | 10-15 seconds |
| Patient deep dive                  | 3-5             | 1.2-2 seconds   | 0.5-1 second         | 3-5 seconds   |
| Med/allergy check                  | 1-2             | 0.4-0.8 seconds | 0.4-0.8 seconds      | 2-3 seconds   |

Sequential execution of the pre-rounding summary exceeds the latency budget. Parallel FHIR calls are necessary. The OpenAI Agents SDK supports parallel tool execution, which should bring total FHIR time within budget.

### 2.2 Database Layer

- **MariaDB 11.8.6** with `utf8mb4` character set
- MariaDB configured with SSL support (`--ssl-ca`, `--ssl_cert`, `--ssl_key`)
- No connection pooling visible at the Docker level
- No Redis or memcached caching layer in the development-easy setup (though a `development-easy-redis` variant exists in the Docker directory)

**Finding:** Every FHIR call hits the database directly. For the pre-rounding summary (40-70 queries in rapid succession), this is acceptable at development scale (1 user) but could bottleneck at production scale (15-20 concurrent hospitalists making morning queries).

**Recommendation:** Monitor database query latency during development. If degradation occurs under concurrent load, consider the Redis variant for FHIR response caching.

### 2.3 Container Resources

The development-easy `docker-compose.yml` does not set explicit resource limits (memory, CPU) on containers. In production, the OpenEMR container and MariaDB should have defined resource limits to prevent one service from starving others — particularly important if the Clinical Co-Pilot agent service runs in the same Docker Compose stack.

### 2.4 Network Architecture

All containers share the default Docker bridge network. FHIR API calls from the agent to OpenEMR travel over this internal network without leaving the host. This is a performance advantage (low latency, no external network hops) and a security advantage (FHIR traffic doesn't traverse the public internet).

---

## 3. Architecture Audit

### 3.1 System Organization

```
┌─────────────────────────────────────────────────────┐
│                  Docker Compose Stack                │
│                                                     │
│  ┌───────────┐  ┌──────────┐  ┌────────────────┐   │
│  │ OpenEMR   │  │ MariaDB  │  │  phpMyAdmin     │   │
│  │ PHP/Apache│──│ 11.8.6   │  │  (DB Admin)     │   │
│  │ Port 8300 │  │ Port 8320│  │  Port 8310      │   │
│  │ Port 9300 │  │          │  │                 │   │
│  └───────────┘  └──────────┘  └────────────────┘   │
│  ┌───────────┐  ┌──────────┐  ┌────────────────┐   │
│  │ CouchDB   │  │ OpenLDAP │  │  Selenium       │   │
│  │ 3.5.1     │  │ (Auth)   │  │  (Testing)      │   │
│  │ Port 5984 │  │ Port 389 │  │  Port 4444      │   │
│  └───────────┘  └──────────┘  └────────────────┘   │
│  ┌───────────┐                                     │
│  │ Mailpit   │                                     │
│  │ (Email)   │                                     │
│  │ Port 8025 │                                     │
│  └───────────┘                                     │
└─────────────────────────────────────────────────────┘
```

### 3.2 Data Storage

| Data Type            | Storage                          | Location                                      |
| -------------------- | -------------------------------- | --------------------------------------------- |
| Patient demographics | MariaDB                          | `patient_data` table                          |
| Encounters           | MariaDB                          | `form_encounter` table                        |
| Lab results          | MariaDB                          | `procedure_result` / `procedure_order` tables |
| Medications          | MariaDB                          | `prescriptions` table                         |
| Allergies            | MariaDB                          | `lists` table (type = 'allergy')              |
| Diagnoses/Problems   | MariaDB                          | `lists` table (type = 'medical_problem')      |
| Clinical notes       | MariaDB                          | Various `form_*` tables                       |
| Patient documents    | CouchDB (optional) or filesystem | Configurable                                  |
| User accounts        | MariaDB + optional LDAP          | `users_secure` table                          |

### 3.3 FHIR API Layer

The FHIR R4 API sits on top of the PHP application and translates FHIR resource requests into SQL queries against the MariaDB database. Key characteristics:

- **FHIR version:** 4.0.1
- **US Core profiles:** 3.1.1, 7.0.0, 8.0.0
- **Authentication:** SMART-on-FHIR OAuth2
- **Supported resources:** 30+ types (see CapabilityStatement analysis in Security Audit)
- **Bulk data:** Supported via Group/$export operation

**Integration point for the Clinical Co-Pilot:** The FHIR API is the primary integration surface. The agent connects as an OAuth2 confidential client, authenticates as the requesting physician, and makes FHIR calls over the internal Docker network. The agent service will be added as an additional container in the same Docker Compose stack.

### 3.4 Access Control System

OpenEMR provides three layers of access control:

1. **Role-based ACL** — Administrators, Physicians, Clinicians, Receptionist roles with configurable permissions per role
2. **Patient Privacy Module** — Optional fine-grained patient-to-user attachment, providing near-absolute isolation of patient records from unauthorized viewers
3. **OAuth2 Scopes** — FHIR API access controlled by granted scopes (user/_.read, patient/_.read, etc.)

**Finding:** The role-based ACL controls what actions a user can perform (view demographics, edit records, prescribe). The Patient Privacy Module controls which patients a user can see. Both are configurable through the OpenEMR admin interface. For the Clinical Co-Pilot, the OAuth2 scope layer is the primary enforcement point, with agent-level panel checking as a defense-in-depth second layer.

### 3.5 Patient-Provider Assignment

The `patient_data` table includes a `providerID` field that links patients to their primary provider. The FHIR Group resource can query patients by practitioner. This is the mechanism the Clinical Co-Pilot will use to build the hospitalist's patient panel — the `get_patient_list` tool will query either the FHIR Group resource or the `providerID` field directly.

**Finding:** The providerID relationship represents primary provider assignment, which may not perfectly map to a hospitalist's daily census (which changes with admissions and transfers). The agent's panel refresh on cache miss is designed to handle this gap.

---

## 4. Data Quality Audit

### 4.1 Sample Data Assessment

OpenEMR's development-easy deployment includes sample patient data loaded during initial setup. The following aspects require verification during agent development:

**Completeness concerns:**

- Lab result data (Observations) may be sparse in sample data — the agent's pre-rounding summary depends on having multiple lab values over time for delta calculations
- Vital signs may lack historical data needed for trend analysis
- Clinical notes (DocumentReference) may be minimal or absent in sample data
- Medication lists may not reflect realistic polypharmacy scenarios typical of hospitalized patients

**Consistency concerns:**

- LOINC coding on lab results — sample data may use inconsistent or missing LOINC codes, which affects the agent's Tier 2 reference range matching
- Date/time formatting — lab timestamps must be consistent for delta calculations and "overnight change" detection
- Patient-provider assignments — sample data may not have providerID set consistently, affecting panel-based authorization

### 4.2 FHIR Data Mapping

The FHIR API maps OpenEMR's internal database tables to standard FHIR resources. Potential data quality issues at this mapping layer:

- `referenceRange` fields on Observation resources may not be populated if the lab data was entered without reference ranges in OpenEMR
- `interpretation` fields (H, L, critical) may be absent, falling back to the agent's Tier 2 hardcoded ranges
- Medication data may be split across `MedicationRequest` (prescriptions) and `MedicationDispense` (pharmacy fills) — the agent needs to handle both

### 4.3 Recommendation

Before building the eval suite, manually review the FHIR responses for several sample patients across all resource types the agent uses. Document which fields are populated, which are empty, and create additional test patient data in OpenEMR to cover edge cases: critical lab values, allergy conflicts, missing medications, incomplete records, and patients with no recent lab data.

---

## 5. Compliance & Regulatory Audit

### 5.1 HIPAA — PHI Handling

**PHI in the system:** Patient demographics, lab results, medications, allergies, diagnoses, clinical notes, encounter history — all PHI under HIPAA.

**Current exposure vectors:**

1. phpMyAdmin (port 8310) provides direct, unrestricted access to all PHI with default credentials
2. MariaDB (port 8320) accessible with root password `root`
3. CouchDB (ports 5984/6984) may contain patient documents with default credentials `admin`/`password`
4. HTTP (port 8300) transmits PHI unencrypted
5. SSL private keys committed to version control

**Agent-specific PHI concerns:**

- PHI will be sent to OpenAI's API for LLM processing — requires a BAA with OpenAI
- Agent responses contain PHI — must be logged in the audit database, not just Langfuse
- Chat history contains PHI — access must be governed by panel-based authorization
- Error messages must never contain raw PHI when sent to external services

### 5.2 Audit Logging

OpenEMR includes a basic audit log accessible at Administration → Others → Audit Log. This log tracks user actions within the OpenEMR UI.

**Gaps for Clinical Co-Pilot:**

- The existing audit log does not capture FHIR API access initiated by the agent
- Token-level LLM costs are not tracked in any existing log
- Verification outcomes (pass/fail/blocked) are not part of the existing audit framework
- The existing log's retention period and accessibility for compliance review need verification

**Resolution:** The agent's own PostgreSQL audit database addresses all of these gaps. Every FHIR call, every LLM interaction, every verification outcome, and every authorization decision is logged with full context. This is the HIPAA compliance system of record for the Clinical Co-Pilot.

### 5.3 Business Associate Agreement

Sending PHI to an external LLM provider (OpenAI) makes that provider a business associate under HIPAA. A BAA must be in place before any real PHI is transmitted.

**For this project:** The assignment instructs to "act as if you have a signed Business Associate Agreement with all LLM providers." The architecture is designed as if a real BAA is in place — PHI is transmitted only to the LLM API, never logged to external cloud services, and all PHI access is audited.

**Production requirement:** Before deploying with real patient data, a BAA must be executed with OpenAI. OpenAI offers BAAs for their healthcare API platform.

### 5.4 Data Retention

HIPAA requires covered entities to retain medical records for 6 years from the date of creation or the date when they were last in effect. The agent's audit database must comply with this requirement.

**Current state:** The development-easy deployment uses Docker volumes for data persistence (`databasevolume`, `couchdbvolume`). These survive container restarts but are tied to the Docker host. There is no automated backup, no retention policy, and no encryption at rest.

**Recommendation:** In production, the audit database should use a managed database service (or at minimum, a dedicated volume with automated backups) with encryption at rest enabled and a 6-year minimum retention policy configured.

### 5.5 Breach Notification

HIPAA requires notification to affected individuals and HHS within 60 days of discovering a breach of unsecured PHI. The development-easy deployment has no breach detection, monitoring, or notification capabilities.

**Recommendation:** While breach notification infrastructure is beyond the scope of this project, the architecture should acknowledge it as a production requirement. The agent's audit database provides the forensic data needed to determine the scope of a breach (which physician accessed which patient data, when, and what was returned).

---

## Appendix: How the Audit Changes the AI Integration Plan

The audit directly shaped the following architectural decisions:

1. **Read-only FHIR scopes** — The discovery that Patient, Practitioner, and DocumentReference support write operations reinforced the decision to restrict the agent to `*.read` scopes at the OAuth2 client registration level.

2. **Dual-layer authorization** — The configurable and sometimes loose nature of OpenEMR's ACL system (Patient Privacy Module is optional and tricky to configure) justified the agent's own panel-based authorization as a defense-in-depth layer.

3. **Parallel FHIR calls** — The 400ms baseline latency per FHIR call means sequential execution of 40-70 calls for the pre-rounding summary would exceed the latency budget. Parallel execution via the Agents SDK is not optional — it's required.

4. **Agent-owned audit database** — OpenEMR's built-in audit log does not capture FHIR API access, LLM interactions, or verification outcomes. A separate PostgreSQL database is necessary for HIPAA compliance of the agent layer.

5. **Production hardening checklist** — The credential and port exposure findings produced a concrete checklist for the transition from development to production deployment: remove phpMyAdmin, close database ports, change all default passwords, replace SSL certificates, disable HTTP.
