"""Eval runner. Two modes:

**W1 category mode (default).** Wraps pytest with category-aware blocking
semantics. Critical Safety + Data Accuracy + Clinical Boundary categories
block the merge (exit non-zero on any failure). Workflow / Failure
Handling / Adversarial are scored — failures report but the runner exits
0 when only those categories fail.

**W2 rubric mode (``--w2-rubrics``).** Runs eval cases that record outcomes
on the five boolean rubrics (W2_ARCHITECTURE.md §8). Aggregates per-rubric
pass-rates, applies absolute thresholds from ``eval/thresholds.json``, and
optionally compares against the previous main-branch run
(``--baseline path/to/last_main_results.json``) for the 5pp regression
gate. The build fails if any rubric is below its absolute threshold OR
more than 5pp below the main-branch baseline.

Usage::

    python -m eval.run_eval                              # W1 — all categories
    python -m eval.run_eval --blocking                   # W1 — blocking only
    python -m eval.run_eval --report-only                # W1 — never exit non-zero
    python -m eval.run_eval --w2-rubrics                 # W2 — default paths
    python -m eval.run_eval --w2-rubrics --baseline last_main.json
    python -m eval.run_eval --w2-rubrics --paths eval/regression_canaries
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

from eval.rubrics import (
    AggregateResult,
    GateOutcome,
    RubricName,
    apply_thresholds,
    read_results,
)
from eval.rubrics import (
    aggregate as aggregate_records,
)

EVAL_DIR = Path(__file__).parent
THRESHOLDS_PATH = EVAL_DIR / "thresholds.json"
RESULTS_PATH = EVAL_DIR / ".eval_results.json"

BLOCKING_MARKERS = ("eval_critical_safety", "eval_data_accuracy", "eval_clinical_boundary")
SCORED_MARKERS = ("eval_workflow", "eval_failure_handling", "eval_adversarial")

# W2 rubric mode default test paths. As phases D/E/F land, additional
# directories (eval/extraction/, eval/retrieval/, eval/end_to_end/) get
# added here. For Phase C only the canaries exist.
W2_DEFAULT_PATHS = ("eval/regression_canaries",)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--w2-rubrics",
        action="store_true",
        help="W2 boolean-rubric mode (vs legacy W1 category mode)",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Path to last_main_results.json for the 5pp regression check (W2 mode).",
    )
    parser.add_argument(
        "--paths",
        nargs="*",
        default=None,
        help="Test paths to run. Defaults: all of eval/ (W1) or eval/regression_canaries (W2).",
    )
    parser.add_argument(
        "--blocking", action="store_true", help="W1 mode: blocking categories only"
    )
    parser.add_argument(
        "--report-only", action="store_true", help="Never exit non-zero"
    )
    args = parser.parse_args()

    if args.w2_rubrics:
        return _run_w2_rubrics(args)
    return _run_w1_categories(args)


# -- W1 category mode (legacy) ------------------------------------------------


def _run_w1_categories(args: argparse.Namespace) -> int:
    blocking_status = _pytest([f"-m {' or '.join(BLOCKING_MARKERS)}"])
    if not args.blocking:
        _pytest([f"-m {' or '.join(SCORED_MARKERS)}"], header="--- scored categories ---")
    if args.report_only:
        return 0
    return blocking_status


def _pytest(extra_args: list[str], *, header: str | None = None) -> int:
    if header:
        print(f"\n{header}")
    return pytest.main([str(EVAL_DIR), "-v", "--tb=short", *extra_args])


# -- W2 rubric mode -----------------------------------------------------------


def _run_w2_rubrics(args: argparse.Namespace) -> int:
    paths = args.paths if args.paths else list(W2_DEFAULT_PATHS)
    pytest_args = [*paths, "-v", "--tb=short"]
    print(f"\n=== W2 Rubric Eval — running pytest on: {paths} ===")
    pytest_status = pytest.main(pytest_args)

    if not RESULTS_PATH.exists():
        print(
            f"\nNo rubric records produced ({RESULTS_PATH} absent). "
            "Either no W2 tests ran or the conftest hook didn't fire."
        )
        return 0 if args.report_only else (pytest_status or 1)

    records = read_results(RESULTS_PATH)
    aggregates = aggregate_records(records)
    thresholds = json.loads(THRESHOLDS_PATH.read_text())
    last_main = _load_baseline(args.baseline)

    outcomes = apply_thresholds(aggregates, thresholds, last_main=last_main)
    _print_w2_report(aggregates, outcomes, last_main, has_baseline=last_main is not None)

    if args.report_only:
        return 0

    failures = [o for o in outcomes if not o.passing]
    if failures:
        print(f"\nFAILED: {len(failures)} rubric(s) did not pass the gate.")
        return 1
    print("\nPASSED: all asserted rubrics meet thresholds.")
    return 0


def _load_baseline(baseline_path: Path | None) -> dict[str, float] | None:
    """Load a prior run's results JSON and aggregate to {rubric: pass_rate}.

    The baseline file is a previous run's ``.eval_results.json`` (records
    format), not a pre-aggregated baseline file. We aggregate on the fly
    so there's only ONE artifact format to manage.
    """
    if baseline_path is None:
        return None
    if not baseline_path.exists():
        print(f"\nWarning: baseline {baseline_path} not found — running with absolute gates only.")
        return None
    baseline_records = read_results(baseline_path)
    baseline_aggs = aggregate_records(baseline_records)
    return {rubric: agg.pass_rate for rubric, agg in baseline_aggs.items()}


def _print_w2_report(
    aggregates: dict[RubricName, AggregateResult],
    outcomes: list[GateOutcome],
    last_main: dict[str, float] | None,
    *,
    has_baseline: bool,
) -> None:
    print("\n=== W2 Rubric Eval — Gate Report ===")
    if not outcomes:
        print("  (no rubrics asserted by any test)")
        return
    header_baseline = " baseline " if has_baseline else "         "
    print(
        f"  {'rubric':<24} {'pass/total':>10} {'rate':>6}  "
        f"{'absMin':>7} {header_baseline} status"
    )
    print(f"  {'-' * 24} {'-' * 10} {'-' * 6}  {'-' * 7} {'-' * 9} {'-' * 6}")
    for o in outcomes:
        agg = aggregates[o.rubric]
        baseline_str = (
            f" {o.last_main_rate:.3f} " if o.last_main_rate is not None else "    -    "
        )
        status = "PASS" if o.passing else "FAIL"
        print(
            f"  {o.rubric:<24} "
            f"{agg.passed:>4}/{agg.total:<5} "
            f"{o.pass_rate:>.3f}  "
            f"{o.absolute_min:>.3f}  "
            f"{baseline_str} "
            f"{status}"
        )
        if not o.passing:
            print(f"           reason: {o.reason()}")
    print("=====================================\n")


def _gate_outcomes_from_records(  # exposed for unit tests
    records_path: Path,
    thresholds_path: Path,
    baseline_path: Path | None = None,
) -> list[GateOutcome]:
    """Pure-function gate evaluation — used by unit tests to exercise the
    aggregation + thresholding without invoking pytest."""
    records = read_results(records_path)
    aggregates = aggregate_records(records)
    thresholds = json.loads(thresholds_path.read_text())
    last_main: dict[str, float] | None
    if baseline_path is None or not baseline_path.exists():
        last_main = None
    else:
        baseline_aggs = aggregate_records(read_results(baseline_path))
        last_main = {str(r): a.pass_rate for r, a in baseline_aggs.items()}
    return apply_thresholds(aggregates, thresholds, last_main=last_main)


__all__ = ["main", "_gate_outcomes_from_records"]


if __name__ == "__main__":
    sys.exit(main())
