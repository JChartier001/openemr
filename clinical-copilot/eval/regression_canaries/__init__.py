"""Regression-canary cases (W2_ARCHITECTURE.md §8.4).

These cases pass *today* because specific guards are in place. They exist
so that if someone weakens a guard — removes a Pydantic validator,
loosens a Literal type, drops the ``extra="forbid"`` config, etc. — the
canary fails loudly in CI before the change can merge.

Each canary records its outcome on the ``schema_valid`` rubric via the
``rubrics`` fixture (see ``eval/conftest.py``). The runner aggregates
per-rubric pass-rates and gates against ``eval/thresholds.json``.

This is the architecture's internal answer to the spec's hard gate:

    "During grading, we will introduce a small regression and confirm
    your CI gate fails. If the eval gate does not block the regression,
    the Week 2 build does not pass."
"""
