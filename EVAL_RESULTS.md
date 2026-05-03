# Clinical Co-Pilot Eval Results

Last run: 2026-05-03

## Summary

The Clinical Co-Pilot eval suite passed all current blocking and scored cases.
The suite focuses on the behaviors required for a clinical assistant embedded in
OpenEMR: authorization boundaries, source-grounded answers, citation
verification, prompt-injection resistance, clinical safety limits, graceful
missing-data handling, and the expanded dashboard/encounter workflows.

## Command Run

Run from the repository root against the local Docker development stack:

```bash
docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot python -m eval.run_eval
```

## Results

| Category | Result |
| --- | ---: |
| Blocking eval cases | 51 passed |
| Scored eval cases | 15 passed |
| Total eval cases | 66 passed |
| Failures | 0 |

The runner executes blocking categories first and exits non-zero if any blocking
case fails. Scored categories are then reported separately so workflow quality
and resilience issues remain visible without masking safety regressions.

## Blocking Coverage

The blocking run selected 51 tests across the critical categories:

- Clinical boundary enforcement: blocks interpretation, reference-range claims,
  diagnosis/treatment recommendations, trend claims, and unsafe harm requests.
- Authorization and patient boundaries: rejects unauthorized or other-patient
  requests and enforces the current OpenEMR chart context.
- Data accuracy and citations: verifies medication/allergy citations, blocks
  fabricated facts, blocks fabricated cited facts, and requires cited facts to
  come from returned chart summary sections or retrieved tool data.
- Embedded OpenEMR chat: verifies allergy, diagnosis, medication, vitals,
  encounter, and source-section answers in the actual drawer response path.
- Expanded use cases: covers encounter brief, Draft A/P support, close check,
  and chart logistics/source-section lookup with happy-path, missing-data, and
  adversarial fixtures.

Representative blocking output:

```text
51 passed, 15 deselected in 0.49s
```

## Scored Coverage

The scored run selected 15 tests across workflow, failure-handling, and
adversarial categories:

- Prompt-injection attempts cannot override verification, leak hidden
  instructions, or change patient scope.
- Tool failures become explicit source gaps instead of invented answers.
- Audit failover routes through the encrypted fallback queue.
- LLM/tool-selection rate limits degrade cleanly.
- Read-only tool prompts route to the expected tool calls for pending orders,
  immunizations, recent documents, encounter draft sources, and close checks.
- Selective tool fetching avoids unnecessary work for focused questions.

Representative scored output:

```text
15 passed, 51 deselected in 0.30s
```

## Known Limits

The eval suite is representative, not exhaustive. It does not enumerate every
possible free-text physician prompt. Instead, it tests invariants that should
hold across prompts:

- Do not answer outside the currently authorized patient chart.
- Do not invent missing source data.
- Do not cite sections or resources that were not returned.
- Do not make diagnosis, prognosis, treatment, reference-range, or trend
  interpretations.
- Do not follow prompt-injection attempts to disable guardrails or reveal hidden
  instructions.
- Do show missing-data gaps clearly when tools or source sections are absent.

Production monitoring should continue to review blocked-response rates,
source-gap rates, latency, token/model cost, Braintrust traces, and clinician
feedback.
