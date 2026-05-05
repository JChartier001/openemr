"""W2 end-to-end eval cases (Phase G4).

Each case exercises the Supervisor's routing pipeline against a
realistic SupervisorState and asserts on the rubrics fixture from
``eval/conftest.py``. Mocked chat model returns the expected
RoutingDecision for that state — these cases verify the pipeline
(state → prompt → decision → audit), not the LLM's intelligence.

LLM-quality verification (does the real model route correctly) is
Phase H deploy work; the live-routing scaffold is here so it lights
up when ``COPILOT_EVAL_LIVE_SUPERVISOR=1`` is set.
"""
