"""W2 extraction eval cases (Phase D5).

Each case exercises ``attach_and_extract`` against a fixture from
``eval/fixtures/{lab-results,intake-forms}/`` and records outcomes on
the rubrics fixture from ``eval/conftest.py``. The runner aggregates
per-rubric pass-rates via ``python -m eval.run_eval --w2-rubrics``.

Test paths use mocked components (chat model, FHIR client, Postgres
pool) so they run without real OpenAI / Postgres / OpenEMR — same
pattern as ``tests/unit/test_attach_and_extract.py``. Variants that
hit real services are scaffolded with ``@pytest.mark.skipif`` markers
and run only when ``COPILOT_EVAL_LIVE_VLM=1`` (and an API key is set).
"""
