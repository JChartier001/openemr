# Clinical Co-Pilot Production Readiness

## Purpose

This document lists the controls that must be in place before Clinical
Co-Pilot is connected to real patient data. The current repository and demo
environment remain synthetic-only and are not HIPAA-cleared.

This is an engineering readiness checklist, not legal advice. Production
deployment needs review by the covered entity's privacy, security, compliance,
and legal teams.

## Regulatory Boundary

Clinical Co-Pilot creates, receives, maintains, or transmits patient chart data
on behalf of a healthcare organization when connected to real OpenEMR data.
Before production PHI is processed, the organization must confirm whether each
service provider is acting as a business associate and execute required
Business Associate Agreements.

Minimum provider review:

- LLM provider.
- Application hosting provider.
- Database, backup, and object-storage providers.
- Logging, tracing, monitoring, and alerting providers.
- Email, incident-management, or support tools that could receive PHI.
- Subprocessors used by any of the above providers.

Relevant HHS references:

- Covered entities and business associates:
  https://www.hhs.gov/hipaa/for-professionals/covered-entities/index.html
- Business associate contract guidance:
  https://www.hhs.gov/hipaa/for-professionals/covered-entities/sample-business-associate-agreement-provisions/index.html
- Security Rule safeguards:
  https://www.hhs.gov/hipaa/for-professionals/security/index.html
- Cloud service provider BAA guidance:
  https://www.hhs.gov/hipaa/for-professionals/faq/2079/what-if-a-hipaa-covered-entity-or-business-associate-uses-a-csp-to-maintain-ephi-without-first-executing-a-business-associate-agreement-with-that-csp/index.html

## Embedded Session Trust Boundary

The embedded OpenEMR drawer uses the active OpenEMR session as the identity and
authorization boundary.

OpenEMR validates before issuing a Co-Pilot bootstrap assertion:

- Request method is `POST`.
- CSRF token is valid for the current OpenEMR session.
- The user has OpenEMR patient clinical-read ACL.
- The requested PID exists in the current chart context.
- The browser-provided patient UUID matches `patient_data.uuid`.
- Optional encounter context belongs to the same patient.

The browser-visible context is intentionally limited to:

- Patient UUID and PID for the current chart.
- Optional encounter ID.
- Current OpenEMR user ID.
- Co-Pilot agent URL.
- OpenEMR bootstrap URL.
- OpenEMR CSRF token.

The embedded drawer must not expose OpenEMR bearer tokens, SMART launch tokens,
FHIR access tokens, database credentials, or raw audit/fallback queue data to
JavaScript.

The Co-Pilot service validates the signed, short-lived bootstrap assertion and
creates its own short-lived Co-Pilot session. Follow-up `/summary` and `/chat`
requests carry only that Co-Pilot session identifier.

Implemented hardening in the development branch:

- Bootstrap assertion nonces are one-time-use within their TTL.
- Demo auth bypass routes are disabled unless explicitly enabled.
- Production configuration rejects development bootstrap secrets.
- Feedback is accepted only when the request ID belongs to the current
  authenticated user and patient.
- The session-store boundary is abstracted so production can replace the
  in-memory store with Redis or Postgres.

Production follow-up:

- Use shared Redis or Postgres for Co-Pilot sessions and consumed bootstrap
  nonces in any multi-worker or multi-instance deployment.
- Add operational tooling for session revocation and nonce/session cleanup.
- Confirm that all OpenEMR ACL checks used by the bootstrap endpoint match the
  customer site's configured roles and patient-data read permissions.

## Network and Deployment Controls

Required before real PHI:

- TLS-only browser traffic. Disable plain HTTP except internal health checks
  that never expose PHI.
- Private service-to-service networking for OpenEMR, the Co-Pilot API, MariaDB,
  Postgres, and any internal FHIR calls.
- No public phpMyAdmin or database admin tools.
- No default credentials in any environment.
- Separate dev, staging, and production environments.
- Production secrets injected by the deployment platform, not committed files.
- Synthetic demo routes disabled in production unless isolated from PHI.
- Restrict inbound access to only the OpenEMR UI, Co-Pilot API routes required
  by the embedded drawer, and approved health endpoints.
- Rate limit Co-Pilot endpoints by user/session/IP where feasible.

## Secrets and Key Rotation

Required secrets:

- `COPILOT_BOOTSTRAP_SECRET`
- `COPILOT_FALLBACK_QUEUE_KEY`
- LLM provider API key or customer-managed model credentials.
- Postgres audit database credentials.
- MariaDB read-only credentials.
- Any Braintrust or tracing credentials.

Production handling:

- Generate high-entropy values outside the repo.
- Store in the hosting platform secret manager or customer-managed vault.
- Rotate on a documented schedule and immediately after suspected exposure.
- Support dual-secret rotation for the bootstrap secret before relying on this
  path in production. Current development code validates one active bootstrap
  secret.
- Confirm fallback queue key rotation procedure before retaining PHI in the
  queue across deployments.

## Audit, Monitoring, and Alerting

The PostgreSQL audit database is the compliance-oriented system of record.
Braintrust or similar tracing tools are developer observability tools and must
not receive PHI unless approved under the customer's governance model and BAA.

Audit events should capture:

- Actor ID and username.
- Patient UUID/PID.
- Encounter ID when present.
- Request type and timestamp.
- Tools/data sections accessed.
- Authorization success or denial.
- Verification status and failure reasons.
- Summary gaps and partial-data status.
- Latency and model usage/cost where applicable.

Alerts should cover:

- Audit database unavailable.
- Fallback queue write failure.
- Repeated authorization denials.
- Co-Pilot API 5xx/error-rate spikes.
- LLM provider timeout/rate-limit spikes.
- Unexpected growth in fallback queue size.
- Latency above clinical targets.

## Backup, Retention, and Deletion

Production must define customer-approved retention before launch:

- Audit database backup frequency, restore tests, and retention.
- Fallback queue retention and purge procedure.
- Application logs retention and PHI redaction rules.
- Braintrust/tracing retention or disabled tracing for PHI environments.
- Contract termination process for return or destruction of PHI, as applicable.

The architecture target is long-lived audit retention suitable for healthcare
audit needs, but exact retention and deletion obligations must be confirmed by
the deploying organization.

## Production Launch Gate

Do not connect to real PHI until all are complete:

- Required BAAs and subprocessors are approved.
- TLS-only and private network paths are verified.
- Default credentials and public admin tools are removed.
- Secrets are generated, stored, and rotated through the approved mechanism.
- Audit DB and encrypted fallback queue are operational.
- Backups are automated and restore-tested.
- Monitoring and alerting are connected to an owner.
- Incident and breach response workflow is documented.
- Synthetic-only demo routes are disabled or isolated from production PHI.
- Co-Pilot session and bootstrap nonce stores are shared across all app
  instances.
- Read-only MariaDB grants include only the required identity, schedule,
  summary, order/result, document-metadata, and encounter-source tables.
- OpenEMR-session drawer flow is validated in the target environment.
- Blocking eval suite, embedded authorization tests, prompt-injection evals,
  feedback ownership tests, and read-only tool tests pass.
