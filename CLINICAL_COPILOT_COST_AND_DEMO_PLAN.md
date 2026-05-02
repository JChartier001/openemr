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

## Scale Table

| Active users | Daily visits | Daily summaries | Daily follow-ups | Daily input tokens | Daily output tokens |
|---:|---:|---:|---:|---:|---:|
| 100 | 1,200 | 1,200 | 2,400 | 7.2M | 0.72M |
| 1,000 | 12,000 | 12,000 | 24,000 | 72M | 7.2M |
| 10,000 | 120,000 | 120,000 | 240,000 | 720M | 72M |
| 100,000 | 1,200,000 | 1,200,000 | 2,400,000 | 7.2B | 720M |

## Demo Script

1. Dashboard: open a patient chart and show the drawer auto-opening.
2. Fresh summary: point out patient narrative, medications, allergies,
   diagnoses, last visit, citations, and refreshed/latency metadata.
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
- Local latency measurements are captured from the embedded drawer.
- Cost table is updated with current contracted model and hosting prices.
- Demo uses synthetic data only.
- Production caveats are stated: BAA, TLS-only, key rotation, backups,
  monitoring, audit retention, breach response, and no default credentials.
  See `CLINICAL_COPILOT_PRODUCTION_READINESS.md`.
