"""W2 verifier + PHI scrubber eval cases (Phase F5).

Each case exercises the W2 verifier or the PHI scrubber against a
realistic envelope/payload and records on the rubrics fixture from
``eval/conftest.py``. The runner aggregates per-rubric pass-rates via
``python -m eval.run_eval --w2-rubrics``.
"""
