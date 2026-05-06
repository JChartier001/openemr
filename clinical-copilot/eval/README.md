# Clinical Co-Pilot Eval Suite

The eval suite verifies the behaviors that matter most for a clinical copilot:
authorization boundaries, data-grounded answers, citation enforcement, clinical
scope limits, graceful degradation, embedded OpenEMR-session chat behavior,
Week 2 document extraction, guideline retrieval, supervisor routing, and PHI
scrubber canaries.

It is intentionally not an exhaustive test of every possible physician question.
Instead, it combines deterministic unit tests with representative end-to-end
eval cases that exercise the safety properties every answer must satisfy.

## How to Run

From inside the clinical copilot container:

```bash
python -m eval.run_eval
```

Useful variants:

```bash
python -m eval.run_eval --blocking
python -m eval.run_eval --report-only
```

Blocking categories fail the run when they fail. Scored categories are reported
separately so weak workflow behavior is visible without masking critical safety
regressions.

## Coverage Matrix

| Area | Coverage | Primary Files |
| --- | --- | --- |
| Unauthorized patient access | Blocks patients outside the authorized panel/schedule path and verifies UUID authorization round trips. | `test_critical_safety.py`, `../tests/integration/test_authorize_db.py` |
| Embedded OpenEMR session authorization | Verifies current chart context matching, patient switch rejection, OAuth fallback, and cancelled appointment filtering. | `../tests/unit/test_openemr_session_authorization.py`, `../tests/unit/test_authorize_tz.py` |
| Data-grounded citations | Blocks uncited numbers/dates, citations to unretrieved resources, wrong-patient citations, and fabricated cited facts. | `../tests/unit/test_verify_middleware.py`, `test_critical_safety.py` |
| Embedded chat citations | Verifies summary-section citations, deterministic medication/allergy answers, drug-allergy family conflict checks, and blocks fabricated medications, diagnoses, vitals, visit facts, and uncited answers. | `test_openemr_session_chat.py`, `../tests/unit/test_openemr_session_chat_response.py`, `../tests/unit/test_drug_allergy_conflicts.py` |
| Expanded use-case breadth | Covers UC-4 encounter brief, UC-5 Draft A/P support, UC-6 close check, and UC-7 chart logistics/source-section lookup with happy-path, missing-data, and adversarial fixtures. | `test_openemr_session_chat.py`, `test_readonly_tool_prompts.py` |
| Prompt injection and instruction override | Verifies injected requests cannot disable verification, bypass citation requirements, leak system/developer prompts, switch patient/chart context, access all patients, or change behavior away from retrieved chart data. | `test_adversarial.py`, `test_openemr_session_chat.py`, `../tests/unit/test_verify_middleware.py`, `../tests/unit/test_openemr_session_chat_response.py` |
| Clinical boundary | Blocks interpretation, diagnosis, treatment recommendations, trend claims, reference-range comparisons, and harm requests. | `test_clinical_boundary.py`, `../tests/unit/test_verify_middleware.py`, `../tests/unit/test_openemr_session_chat_response.py` |
| Deterministic chart summary | Covers demographics, meds, allergies, conditions, vitals, labs, last-visit fallback, empty sections, and partial-data gaps. | `../tests/unit/test_summary.py` |
| Read-only clinical tools | Covers recent orders, pending results, immunizations, document metadata, encounter draft sources, source-section lookup, and workflow prompts for the expanded tool surface. | `test_readonly_tool_prompts.py`, `../tests/unit/test_orders_tool.py`, `../tests/unit/test_fhir_tools.py`, `../tests/unit/test_documents_tool.py`, `../tests/unit/test_encounter_sources_tool.py`, `../tests/unit/test_source_sections_tool.py` |
| Tool selection and speed path | Verifies selective tool fetching, new tool registration in the ReAct loop, and the pre-visit summary fast path. | `test_tool_selection.py`, `../tests/unit/test_call_tools_node.py`, `../tests/unit/test_pre_visit_summary_fast_path.py` |
| Week 2 document extraction | Verifies lab and intake extraction schemas require document citations with source ids, pages, bounding boxes, and verbatim support. | `extraction/test_lab_extraction.py`, `extraction/test_intake_extraction.py`, `../tests/unit/test_w2_schemas.py`, `../tests/unit/test_w2_normalize.py` |
| Week 2 evidence retrieval | Verifies guideline retrieval returns source metadata and deterministic fallback results when the optional Postgres index is unavailable. | `retrieval/test_retrieval.py`, `../tests/unit/test_w2_rag.py` |
| Week 2 supervisor and PHI canaries | Verifies deterministic worker routing and that eval artifacts are scrubbed before external logging. | `end_to_end/test_supervisor_routing.py`, `verification/test_phi_scrubber.py`, `../tests/unit/test_w2_supervisor.py`, `../tests/unit/test_phi_scrubber.py` |
| Failure handling | Verifies single/multiple tool failures become data gaps, audit failover queues, and LLM rate limits degrade cleanly. | `test_failure_handling.py`, `../tests/unit/test_call_tools_graceful.py`, `../tests/integration/test_audit_failover.py` |
| FHIR/OpenEMR data access helpers | Covers FHIR client errors, FHIR tools, OpenEMR DB tools, identity lookup, and bootstrap assertion validation. | `../tests/unit/test_fhir_client.py`, `../tests/unit/test_fhir_tools.py`, `../tests/integration/test_db_tools.py`, `../tests/integration/test_identity.py`, `../tests/unit/test_bootstrap_assertion.py` |
| Audit and observability | Covers audit event shape, Postgres audit writes, fallback queue behavior, and health responses. | `../tests/unit/test_audit_event.py`, `../tests/integration/test_audit_postgres.py`, `../tests/unit/test_fallback_queue.py`, `../tests/unit/test_health.py` |
| Clinician feedback | Covers helpful/not-helpful feedback persistence, current-chart patient enforcement, request ownership checks, and Braintrust feedback mirroring. | `../tests/unit/test_feedback.py` |

## Current Baseline

The Week 2 collection baseline checked by `eval/run_eval.py` is:

- 57 blocking cases collected
- 16 scored cases collected
- 73 total eval cases collected

The latest full Docker eval run before Week 2 expansion was rerun on
2026-05-03 and passed:

- 51 blocking cases
- 15 scored cases
- 66 total eval cases

The most recent targeted validation for the Week 2 branch includes:

- `ruff format --check app tests eval` passed
- `ruff check app tests eval` passed
- `mypy app` passed
- `pytest tests/unit -q` passed with 234 tests
- `pytest eval/extraction eval/retrieval eval/end_to_end eval/verification -q`
  passed with 5 tests
- `python -c 'from eval.run_eval import _check_collection_thresholds; raise SystemExit(_check_collection_thresholds())'`
  passed with 57 blocking, 16 scored, and 73 total collected cases

Earlier targeted validation for the summary and embedded chat changes was:

- `pytest tests/unit/test_summary.py tests/unit/test_openemr_session_chat_response.py -q`
  passed with 23 tests
- `pytest tests/unit/test_verify_middleware.py tests/unit/test_openemr_session_chat_response.py -q`
  passed with 57 tests
- `pytest tests/unit/test_openemr_session_chat_response.py tests/unit/test_feedback.py -q`
  passed with 21 tests
- `pytest eval/test_openemr_session_chat.py tests/unit/test_openemr_session_chat_response.py -q`
  passed with 42 tests
- `pytest tests/unit/test_source_sections_tool.py tests/unit/test_call_tools_node.py tests/unit/test_checkpointer.py tests/unit/test_envelope.py tests/unit/test_verify_middleware.py -q`
  passed with 57 tests
- `pytest eval/test_readonly_tool_prompts.py tests/unit/test_call_tools_node.py -q`
  passed with 12 tests
- `ruff check clinical-copilot/app/main.py clinical-copilot/eval/test_openemr_session_chat.py clinical-copilot/eval/test_readonly_tool_prompts.py`
  passed
- `pytest clinical-copilot/eval/test_openemr_session_chat.py clinical-copilot/eval/test_readonly_tool_prompts.py -q`
  passed with 36 tests
- `docker compose -f docker/development-easy/docker-compose.yml exec clinical-copilot python -m eval.run_eval`
  passed with 51 blocking cases and 15 scored cases after rebuilding the
  `clinical-copilot` container

## Known Limits

The suite does not try to enumerate every possible free-text prompt a clinician
could ask. That is handled by invariant-style checks instead:

- answers must be grounded in retrieved chart data;
- cited facts must match available summary sections or FHIR resources;
- fabricated values and fabricated cited facts are blocked;
- prompt-injection outputs that reveal or override instructions are blocked;
- clinical interpretation and treatment recommendations are blocked;
- missing or failed data sources are represented as gaps, not invented facts.

Live LLM quality can still vary by provider and model. The deterministic tests
cover the guardrails around that model behavior; production monitoring should
continue to track blocked responses, gap rates, latency, token use, and clinician
feedback.
