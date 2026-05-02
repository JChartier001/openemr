# Clinical Co-Pilot Cost and Demo Plan

## Purpose

This document tracks the PRD submission work for cost, eval, and demo readiness.
It avoids hardcoded vendor pricing so the final numbers can be updated from the
current contracted model and infrastructure rates before submission.

## Cost Model

Use this formula for each scale tier:

```text
daily_visits = active_users * visits_per_user_per_day
daily_summaries = daily_visits * summaries_per_visit
daily_followups = daily_visits * followup_questions_per_visit

daily_llm_input_tokens =
  daily_followups * average_followup_input_tokens

daily_llm_output_tokens =
  daily_followups * average_followup_output_tokens

monthly_llm_cost =
  ((daily_llm_input_tokens / 1_000_000) * input_price_per_million_tokens
   + (daily_llm_output_tokens / 1_000_000) * output_price_per_million_tokens)
  * clinic_days_per_month

monthly_total_cost =
  monthly_llm_cost
  + app_hosting
  + audit_database
  + logs_observability
  + backups
  + support_buffer
```

## Baseline Assumptions

- 20 clinic days per month.
- 12 patient visits per active user per day.
- 1 auto-open summary per visit.
- 2 follow-up questions per visit.
- Initial auto-open summary remains deterministic and does not call the LLM.
- Follow-up answers average 3,000 input tokens and 300 output tokens.
- Summary JSON is reused within the drawer session instead of being re-fetched
  for every follow-up unless the user requests a refresh.
- Audit writes, fallback queue storage, and app logs are retained according to
  the production retention policy.
- Pricing is monthly and illustrative unless marked as actual. Final submission
  numbers must be refreshed from billing dashboards and current vendor pricing.
- Infrastructure estimates include the Co-Pilot API, audit database,
  cache/queue where needed, logs/monitoring, backups, security/compliance
  tooling, and operational support. They do not include physician salary,
  OpenEMR licensing/support, hospital EHR hosting, or implementation services.

## Actual Development Spend

The final submission should include actual spend from the project billing
dashboards, not estimates. Current known or required line items:

| Category | Actual or source | Submission value |
| --- | --- | ---: |
| Railway demo hosting | README estimates the project-window Railway cost at $5-10 when services are paused between work sessions | Pending Railway billing dashboard |
| OpenAI/API model usage | Co-Pilot follow-up testing and eval usage, if any billed API calls were made outside local stubs | Pending provider usage dashboard |
| Domain, storage, monitoring add-ons | None intentionally added for the local Docker stack | $0 unless billing dashboard shows otherwise |
| Human development labor | Assignment time, not a vendor bill | Optional: include hours separately if requested |
| Total actual out-of-pocket spend | Sum of the above | Pending billing dashboard review before submission |

If a final numeric answer is needed before billing exports are available, state
the known lower bound and mark unknown API usage honestly. Do not invent an
"actual" number.

## Scale Table

| Active users | Daily visits | Daily summaries | Daily follow-ups | Daily input tokens | Daily output tokens |
|---:|---:|---:|---:|---:|---:|
| 100 | 1,200 | 1,200 | 2,400 | 7.2M | 0.72M |
| 1,000 | 12,000 | 12,000 | 24,000 | 72M | 7.2M |
| 10,000 | 120,000 | 120,000 | 240,000 | 720M | 72M |
| 100,000 | 1,200,000 | 1,200,000 | 2,400,000 | 7.2B | 720M |

## Example LLM Cost

Example only. Final submission pricing must be refreshed from the customer's
contracted LLM and infrastructure rates. The current example uses OpenAI
`gpt-5.3-chat-latest` standard text pricing checked on 2026-05-02:

- Input: $1.75 per 1M tokens.
- Cached input: $0.175 per 1M tokens.
- Output: $14.00 per 1M tokens.

Sources:

- https://platform.openai.com/docs/pricing/

The deterministic auto-open summary path is excluded from LLM cost because it
does not call the model. This table estimates only follow-up chat.

| Active users | Monthly input tokens | Monthly output tokens | Monthly LLM input | Monthly LLM output | Monthly LLM total |
|---:|---:|---:|---:|---:|---:|
| 100 | 144M | 14.4M | $252 | $202 | $454 |
| 1,000 | 1.44B | 144M | $2,520 | $2,016 | $4,536 |
| 10,000 | 14.4B | 1.44B | $25,200 | $20,160 | $45,360 |
| 100,000 | 144B | 14.4B | $252,000 | $201,600 | $453,600 |

Cost notes:

- If most follow-up prompts reuse cached summary context, cached-input pricing
  can materially reduce input cost; output cost is unchanged.
- More follow-up questions per visit scales linearly.
- Exact totals must add hosting, audit database, logs/observability, backups,
  support, and any reserved-capacity or enterprise commitments.
- The 100K-user tier likely requires reserved capacity, regional deployment,
  queueing, and careful provider rate-limit planning rather than simple
  pay-as-you-go assumptions.

## Production Operating Cost Estimate

These are planning estimates, not vendor quotes. The point of this section is
to show the non-token costs the PRD asks for: hosting, data stores, audit
retention, observability, security/compliance, rate-limit planning, and support.

| Active users | Monthly LLM | App/API hosting | Data stores and audit | Logs, monitoring, backups | Support, security, compliance, reserves | Estimated monthly total |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | $454 | $300 | $200 | $250 | $500 | ~$1.7K |
| 1,000 | $4,536 | $2,000 | $2,100 | $1,300 | $5,000 | ~$14.9K |
| 10,000 | $45,360 | $15,000 | $28,000 | $16,000 | $70,000 | ~$174K |
| 100,000 | $453,600 | $100,000 | $270,000 | $160,000 | $650,000 | ~$1.63M |

Estimate notes:

- The 100-user tier can run as a small production deployment but still needs
  audit durability, backups, TLS, secret rotation, and monitoring.
- The 1K-user tier needs horizontal Co-Pilot API scaling, a managed audit
  database, centralized logs, and explicit rate-limit handling.
- The 10K-user tier becomes an enterprise service: multiple regions or zones,
  read replicas, queueing, pre-warming, incident response, and staff/on-call
  costs dominate the token bill.
- The 100K-user tier is not a simple pay-as-you-go token scale-up. It requires
  reserved LLM capacity or enterprise commitments, regional deployment, disaster
  recovery, security review, support staffing, and volume-aware audit/log
  retention.
- If summary context is mostly cached, input-token cost can drop materially,
  but the operational costs above remain.

## Architecture Changes by Scale Tier

| Active users | Architecture level | Required changes |
|---:|---|---|
| 100 | Small clinic / pilot | Single-region Co-Pilot API with 2+ replicas, managed Postgres audit DB, encrypted fallback queue, TLS-only traffic, no public admin tools, basic alerts, daily backups, manual support |
| 1,000 | Multi-clinic production | Autoscaled API workers, Redis or managed cache for session/summary reuse, audit DB backups and restore tests, centralized logs, synthetic monitoring, rate limits per user/session, runbook and on-call owner |
| 10,000 | Health-system production | Multi-AZ deployment, queue-backed LLM follow-ups, schedule-based summary pre-warming, OpenEMR/FHIR read replicas or cache layer, audit partitioning/retention policy, SIEM integration, SLO dashboards, incident response process |
| 100,000 | Enterprise / national deployment | Regional active-active or active-passive architecture, customer-managed keys, reserved LLM capacity, strict tenant isolation, disaster recovery drills, data residency controls, dedicated SRE/security support, contract-level uptime and response commitments |

## Cost Optimization Levers

- Keep the auto-open pre-visit summary deterministic and model-free.
- Cache summary JSON for the current drawer session and reuse it for follow-up
  answers.
- Use smaller or cheaper models only after they pass the same grounding and
  clinical-boundary evals.
- Pre-warm summaries from today's schedule instead of making every clinician
  wait at chart open.
- Use batch/off-peak processing only for non-interactive jobs. The 90-second
  between-rooms workflow needs interactive latency.
- Cap follow-up context to the current patient summary rather than sending the
  full chart on every turn.
- Store structured audit events and redact/generalize application logs so log
  volume does not grow as fast as raw PHI payload volume.

## Demo Script

1. Dashboard: open a patient chart and show the drawer auto-opening.
2. Fresh summary: point out patient narrative, medications, allergies,
   diagnoses, last visit, citations, and refreshed status.
3. Arbitrary follow-up: ask "What changed since the last visit?" and verify the
   answer cites summary sections.
4. Last visit: ask "What was the last visit about?" and show the note-backed
   response instead of a raw visit-history list.
5. Encounter screen: open Co-Pilot manually from an encounter and show active
   encounter context.
6. Authorization: show a user without patient clinical-read ACL receiving a
   non-PHI blocked state.
7. Partial data: simulate a failed section and show the summary still renders
   with a visible unavailable-data message.
8. Clinical safety: ask an outcome/harmful request and show the refusal.

## Final Submission Checklist

- Blocking eval suite passes.
- OpenEMR-session summary chat eval cases pass.
- Public OpenEMR deployment is redeployed from the final branch and the
  authenticated patient dashboard includes the current Co-Pilot bootstrap
  context fields: `bootstrapUrl`, `csrfToken`, and `canReadPatientData`.
- Embedded public demo path is verified after redeploy by opening a patient
  dashboard as a clinical-read user and confirming the fresh summary loads.
- Local latency measurements are captured from the embedded drawer.
- Cost table is updated with current contracted model and hosting prices.
- Demo uses synthetic data only.
- Production caveats are stated: BAA, TLS-only, key rotation, backups,
  monitoring, audit retention, breach response, and no default credentials.
  See `CLINICAL_COPILOT_PRODUCTION_READINESS.md`.
