"""Eval runner. Wraps pytest with category-aware blocking semantics.

Critical Safety + Data Accuracy categories block the merge (exit non-zero on
any failure). Workflow / Failure Handling / Adversarial are scored — failures
report but the runner exits 0 when only those categories fail.

Usage:
    python -m eval.run_eval                # all categories
    python -m eval.run_eval --blocking     # blocking categories only
    python -m eval.run_eval --report-only  # never exit non-zero
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

EVAL_DIR = Path(__file__).resolve().parent
BASELINE_PATH = EVAL_DIR / "baseline.json"

BLOCKING_MARKERS = ("eval_critical_safety", "eval_data_accuracy", "eval_clinical_boundary")
SCORED_MARKERS = ("eval_workflow", "eval_failure_handling", "eval_adversarial")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--blocking", action="store_true", help="run only blocking categories")
    parser.add_argument("--report-only", action="store_true", help="never exit non-zero")
    parser.add_argument(
        "--skip-thresholds",
        action="store_true",
        help="skip eval collection count regression checks",
    )
    args = parser.parse_args()

    threshold_status = 0 if args.skip_thresholds else _check_collection_thresholds()
    blocking_status = _run([f"-m {' or '.join(BLOCKING_MARKERS)}"])
    if not args.blocking:
        _run([f"-m {' or '.join(SCORED_MARKERS)}"], header="--- scored categories ---")

    if args.report_only:
        return 0
    return blocking_status or threshold_status


def _run(extra_args: list[str], *, header: str | None = None) -> int:
    if header:
        print(f"\n{header}")
    return pytest.main([str(EVAL_DIR), "-v", "--tb=short", *extra_args])


def _check_collection_thresholds() -> int:
    baseline = _load_baseline()
    max_regression_pct = float(baseline.get("max_regression_pct", 5))
    blocking_count = _collect_count(f"{' or '.join(BLOCKING_MARKERS)}")
    scored_count = _collect_count(f"{' or '.join(SCORED_MARKERS)}")
    total_count = _collect_count("")
    failures = [
        _threshold_failure(
            "blocking_cases",
            blocking_count,
            int(baseline.get("blocking_cases", 0)),
            max_regression_pct,
        ),
        _threshold_failure(
            "scored_cases",
            scored_count,
            int(baseline.get("scored_cases", 0)),
            max_regression_pct,
        ),
        _threshold_failure(
            "total_cases",
            total_count,
            int(baseline.get("total_cases", 0)),
            max_regression_pct,
        ),
    ]
    active_failures = [failure for failure in failures if failure]
    if active_failures:
        for failure in active_failures:
            print(f"::error::{failure}")
        return 1
    print(
        "Eval collection gate passed: "
        f"blocking={blocking_count}, scored={scored_count}, total={total_count}"
    )
    return 0


def _load_baseline() -> dict[str, Any]:
    with BASELINE_PATH.open("r", encoding="utf-8") as handle:
        return dict(json.load(handle))


def _collect_count(marker_expr: str) -> int:
    args = [sys.executable, "-m", "pytest", str(EVAL_DIR), "--collect-only", "-q"]
    if marker_expr:
        args.extend(["-m", marker_expr])
    result = subprocess.run(  # noqa: S603 - args are built from constants and sys.executable.
        args,
        cwd=EVAL_DIR.parent,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        return 0
    return _count_collected_nodeids(result.stdout)


def _count_collected_nodeids(output: str) -> int:
    return sum(1 for line in output.splitlines() if line.startswith("eval/") and "::" in line)


def _threshold_failure(
    name: str,
    actual: int,
    baseline: int,
    max_regression_pct: float,
) -> str | None:
    minimum = math.ceil(baseline * (1 - max_regression_pct / 100))
    if actual < minimum:
        return (
            f"{name} collected {actual}, below allowed minimum {minimum} "
            f"(baseline {baseline}, max regression {max_regression_pct:g}%)"
        )
    return None


if __name__ == "__main__":
    sys.exit(main())
