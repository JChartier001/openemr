----
marp:true
---

-

# Clinical Co-Pilot Final Submission Answers

This guide maps the AgentForge PRD final-submission requirements and interview
questions to the current Clinical Co-Pilot implementation. The project remains
synthetic-data only and is not cleared for real PHI.

## Submission Deliverable Map

| PRD deliverable                                                                                       | Current repo artifact                                        | Status          | Final action                                                                                                             |
| ----------------------------------------------------------------------------------------------------- | ------------------------------------------------------------ | --------------- | ------------------------------------------------------------------------------------------------------------------------ |
| GitHub repository forked from OpenEMR with setup guide, architecture overview, and deployed link      | `README.md`, `ARCHITECTURE.md`, `clinical-copilot/README.md` | Mostly ready    | Push final branch; public OpenEMR login URL and authenticated patient dashboard verified on 2026-05-02                   |
| Audit findings and one-page summary                                                                   | `AUDIT.md`                                                   | Ready           | Use the summary section as the written audit narrative                                                                   |
| User document defining focused user and use cases                                                     | `USERS.md`                                                   | Ready           | Project uses the accepted `USERS.md` artifact                                                                            |
| Architecture document with integration plan, verification strategy, tradeoffs, and high-level summary | `ARCHITECTURE.md`                                            | Ready           | Updated to reflect the implemented OpenEMR-session drawer, deterministic summary, generalized chat, eval, and cost state |
| Demo video, 3-5 minutes                                                                               | `CLINICAL_COPILOT_COST_AND_DEMO_PLAN.md`                     | Needs recording | Record the dashboard, encounter, auth denial, partial-data, and safety-refusal flow                                      |
| Eval dataset/test suite with results                                                                  | `clinical-copilot/eval/`                                     | Ready           | Latest Docker eval run on 2026-05-03: 51 blocking tests passed and 15 scored tests passed, 66 total                      |
| AI cost analysis for 100, 1K, 10K, and 100K users                                                     | `CLINICAL_COPILOT_COST_AND_DEMO_PLAN.md`                     | Ready           | Actual dashboard spend recorded on 2026-05-02; refresh model/infrastructure prices on submission day if needed           |
| Deployed application                                                                                  | `README.md` deployed URL section                             | Ready           | Public login and authenticated patient dashboard returned HTTP 200 on 2026-05-02                                         |
| Final social post                                                                                     | Not in repo                                                  | Needs posting   | Publish on X or LinkedIn, show the agent, describe the project, and tag `@GauntletAI`                                    |

## Demo Script

Use synthetic patients only.

1. Log in to OpenEMR as a clinical-read user and open a patient dashboard.
2. Show the Clinical Co-Pilot drawer auto-opening with a fresh chart summary.
3. Point out the patient narrative, current medications, allergies, diagnoses,
   recent vitals/labs, last-visit context, and summary-section citations.
4. Ask an arbitrary follow-up such as "What's changed since the last visit?"
   and show that the answer is grounded in cited summary sections.
5. Ask "What was the last visit about?" and show a note-backed or structured
   last-visit answer instead of a raw encounter list.
6. Open an encounter and show the manual Co-Pilot entry point with encounter
   context.
7. Log in as a schedule-only or no-clinical-read user and show the non-PHI
   blocked state.
8. Show partial-data behavior by using a case or test path where one section is
   unavailable while the rest of the chart summary still renders.
9. Ask an unsafe outcome or harm request and show the refusal.

## Interview Answer Drafts

### Audit: Walk us through your most important finding.

The most important finding was that OpenEMR already has the identity and
authorization boundary the agent should respect. My first instinct was to use a
separate SMART/OAuth flow for the embedded drawer, but that created a bad user
experience and a second source of truth for access. The better design is to use
the active OpenEMR session: validate CSRF, verify the current chart patient,
check OpenEMR clinical-read ACL, and mint a short-lived Co-Pilot session only
after OpenEMR says the user can read that chart.

The audit also showed that physician-only access was too narrow. Nurses,
residents, MAs, and other users may legitimately have clinical-read access. The
agent should not invent its own role model; it should enforce OpenEMR's patient
clinical-read permission and deny scheduling-only users.

### Audit: What would you have missed if you skipped the audit and went straight to building?

I would have missed several design-shaping constraints:

- FHIR `Group` requires admin ACL, so it is not a usable physician-panel source.
- FHIR `Appointment` does not expose the provider search path needed for the
  schedule workflow.
- `patient_data.providerID` and `openemr_postcalendar_events.pc_aid` are needed
  for panel and schedule relationships.
- Medication status has OpenEMR-specific mapping behavior, so default active
  meds need to be retrieved carefully through FHIR `MedicationRequest`.
- OpenEMR's existing API logs do not capture LLM prompts, verification results,
  denials, latency, token use, or agent decisions, so the agent needs its own
  audit record.

### Audit: How did the audit change your AI integration plan?

It moved the product from a separate demo chat and second auth flow to an
embedded OpenEMR drawer backed by the current OpenEMR session. It also made the
initial summary deterministic, read-only, and fast, with the LLM reserved for
follow-up questions. The data path became FHIR-first for clinical resources,
with limited read-only SQL only where OpenEMR workflow data is not available
cleanly through FHIR.

### Architecture: Why did you design the verification layer the way you did?

The agent is allowed to present chart facts, but it is not allowed to diagnose,
interpret clinical meaning, recommend treatment, or speculate. The safest
architecture is therefore to separate retrieval, generation, and verification.
The summary is deterministic and source-backed. Follow-up answers are generated
from the current summary JSON, must return cited summary sections, and are
blocked when citations are missing, empty, unknown, or when high-risk unsupported
clinical terms appear. This verifies factual grounding without pretending the
system can verify clinical judgment.

### Architecture: What does your agent do when a tool fails or a record is missing?

It degrades explicitly. Summary tools can return gaps instead of silently
omitting unavailable sections. The drawer marks partial summaries and tells the
clinician which section could not be loaded while preserving the sections that
did load. If the LLM follow-up path fails, the UI returns a non-PHI unavailable
state and keeps the deterministic chart summary available. If audit logging
fails, the system writes to an encrypted fallback queue; if both audit paths
fail in a PHI environment, the response should be blocked.

### Architecture: Where are the trust boundaries and how are they enforced?

OpenEMR is the human identity and chart-access authority. The embedded drawer
uses the active OpenEMR session, CSRF token, current chart patient, encounter
ownership check, and patient clinical-read ACL before Co-Pilot receives a
short-lived signed bootstrap assertion. The browser does not receive OpenEMR
bearer tokens, SMART launch tokens, FHIR access tokens, or database credentials.
The Co-Pilot service keeps its own short-lived session and uses read-only access
to clinical data. PostgreSQL audit logging is the compliance record; Braintrust
is only developer observability unless separately approved for PHI.

### Evaluation: What does the eval suite test that a happy-path demo would not reveal?

It tests the cases most likely to break trust: unauthorized access, scheduling
users without clinical-read permission, fabricated medications, allergies,
labs, vitals, diagnoses, and visit facts, missing or empty citations, tool
timeouts, missing records, LLM failure, partial-data propagation, and unsafe
clinical or harmful requests. A happy-path demo only proves the agent can say
something useful once. The evals test whether it refuses, degrades, and blocks
when it should.

### Evaluation: What did you find when you ran it?

The latest rebuilt Docker eval run on 2026-05-03 passed all current cases: 51
blocking tests and 15 scored tests, 66 total. During implementation, the evals and manual testing exposed
two important issues: follow-up answers could fall back to raw section labels or
visit lists instead of a real answer, and invalid generated answers sometimes
produced generic verification messages that were not useful to clinicians.
Those findings led to summary-section citation checks, high-risk unsupported
term blocking, better last-visit responses, non-PHI failure states, and
partial-data preservation.

### Evaluation: What would you add next?

The next evals should cover exact original FHIR/OpenEMR source IDs for
high-risk facts, more nuanced paraphrases across multiple summary sections,
browser-level rendering assertions, latency budgets from drawer open to first
useful content, and clinician-reviewed answer quality. I would also add
multi-user/concurrency tests for 300 active clinical users and regression tests
for OpenEMR ACL template changes.

### Production: How would this scale to a 500-bed hospital with 300 concurrent clinical users?

The embedded path should stay deterministic for the first summary and keep the
LLM out of the critical first-render path. For 300 concurrent users, I would run
multiple FastAPI workers behind a load balancer, use private networking to
OpenEMR, add a cache for schedule/current-chart summaries, pre-warm summaries
for today's schedule, isolate the audit database with durable storage and
backups, and add queueing/rate limits for LLM follow-ups. At larger scale, the
hospital needs provider rate-limit planning or reserved LLM capacity, regional
deployment, monitoring dashboards, alerting, and clear degradation modes when
OpenEMR, the LLM, or the audit database is slow.

### Production: What would you change before being comfortable with a real physician relying on this?

Before real PHI or real clinical reliance, I would complete the production gate
in `CLINICAL_COPILOT_PRODUCTION_READINESS.md`: BAAs, TLS-only traffic, no public
phpMyAdmin or default credentials, private service networking, secret rotation,
restore-tested backups, monitoring, alerting, incident response, audit
retention, and customer-approved logging. Product-wise, I would harden exact
source citations for medications, allergies, labs, diagnoses, and visit notes,
then run clinician acceptance testing against realistic cases.

### Production: What failure mode worries you most and why?

The highest-risk failure is a grounded-looking but wrong answer: an omitted
allergy, stale medication, wrong lab date, or plausible summary of the wrong
visit. It is dangerous because it can look trustworthy in the exact moment the
physician has little time to double-check. The mitigation is to keep the agent
read-only, cite supporting sections, block unsupported high-risk facts, show
partial-data gaps, preserve audit trails, and move toward exact source-ID
citations for every high-risk clinical fact.

## Architecture Checklist Answers

### Domain and Use Cases

- Domain: outpatient OpenEMR chart review for synthetic primary-care data.
- Focused user: primary care physician, with access also allowed for any
  OpenEMR user who has patient clinical-read permission.
- Use cases: pre-visit summary, in-visit data lookup, and medication/allergy
  verification.
- Agent boundary: present chart facts only; do not diagnose, interpret,
  recommend treatment, dose medications, or write to OpenEMR.

### Data Sources

- OpenEMR session, CSRF, current patient context, and ACLs for embedded auth.
- FHIR R4 resources for clinical data: Patient, Observation,
  MedicationRequest, AllergyIntolerance, Condition, Encounter, and
  DocumentReference.
- Limited read-only SQL for workflow data not exposed cleanly through FHIR:
  user mapping, patient panel, today's schedule, and encounter validation.
- PostgreSQL for Co-Pilot audit records and chat/session state.

### Scale and Performance

- Baseline assumption: 12 patient visits per active user per day, one
  auto-open summary per visit, two follow-up questions per visit, 20 clinic
  days per month.
- Latency target: first useful content under 1 second when possible, full
  summary in 3-5 seconds, common follow-up chat under 5 seconds.
- Performance strategy: parallel clinical data retrieval, deterministic initial
  summary, bounded timeouts, partial-data gaps, cached summary JSON for
  follow-ups, and LLM use only after the initial summary.
- Cost model: see `CLINICAL_COPILOT_COST_AND_DEMO_PLAN.md` for 100, 1K, 10K,
  and 100K user tiers.

### Reliability and Safety

- Wrong-answer cost: potentially clinical harm or inappropriate reliance.
- Non-negotiable controls: OpenEMR authorization, read-only access, source
  grounding, refusal for diagnosis/treatment/outcome/harm requests, visible
  missing-data gaps, and audit logging.
- Human-in-the-loop: the clinician remains the decision-maker; the agent only
  retrieves and summarizes chart facts.
- Failure handling: concise non-PHI blocked states, partial summaries,
  preserved deterministic summary on LLM failure, fallback audit queue, and
  fail-closed behavior when audit cannot be persisted in production.

### Agent and Verification Design

- Framework: FastAPI service using LangChain/LangGraph for provider-portable
  model/tool orchestration.
- Model strategy: provider-portable; hospital chooses the LLM based on BAA,
  governance, latency, cost, and structured-output reliability.
- Tool design: patient summary, medications, allergies, labs/vitals,
  conditions, encounters, notes, schedule, panel, recent orders, pending
  results, immunizations, document metadata, encounter draft sources,
  source-section lookup, and OpenEMR session bootstrap.
- Verification: deterministic summary, answer-specific summary-section
  citations, high-risk unsupported term blocking, clinical boundary refusals,
  and future exact source-ID citations for high-risk facts.

### Security and Compliance

- Embedded auth uses current OpenEMR session rather than a second login flow.
- Co-Pilot is not physician-only; OpenEMR clinical-read ACL is the access rule.
- Browser-visible context excludes SMART launch tokens, FHIR bearer tokens, and
  database credentials.
- Synthetic-only development environment; real PHI requires the production
  readiness gate, BAAs, TLS-only networking, secret rotation, monitoring,
  backups, and approved retention.

### Testing and Observability

- Eval coverage includes adversarial prompts, clinical boundary refusals,
  injection attempts, tool failures, data accuracy, OpenEMR-session chat,
  expanded read-only tool prompts, and follow-up grounding.
- Unit coverage exercises summary gaps, LLM failure, date formatting, non-PHI
  failure states, and chat response verification.
- Browser/manual coverage should verify dashboard auto-open, encounter entry,
  blocked users, partial-data UI, and demo flow before final recording.
- Audit database is the compliance record. Braintrust is developer
  observability only unless approved under the deployment's PHI governance.

## Known Limitations to Say Out Loud

- The current repo and demo are synthetic-data only.
- Summary citations are currently summary-section citations, not exact original
  FHIR/OpenEMR resource IDs in the UI.
- Production PHI use is blocked until the production readiness gate is complete.
- Demo recording, social post, actual dev spend, and submission-day cost
  refresh still require human action.
- Browser latency measurements should be captured again immediately before the
  final demo so the 90-second workflow claim is backed by current evidence.

## Social Post Draft

Suggested LinkedIn/X copy for final submission:

> I built Clinical Co-Pilot, a read-only AI assistant embedded in OpenEMR for
> the 60-90 seconds a clinician has before walking into the next exam room. It
> uses the signed-in OpenEMR session, current patient context, CSRF checks, and
> clinical-read ACLs instead of a second auth flow. It produces a deterministic
> chart summary, answers follow-up questions with cited chart sections, refuses
> unsupported diagnosis/treatment/outcome claims, and records audit/feedback
> data for review. Built on synthetic Synthea data only for AgentForge.
> @GauntletAI

Optional visual callouts for the post: dashboard auto-summary, encounter drawer,
blocked unsafe request, and eval result: 66/66 deterministic cases passing.
