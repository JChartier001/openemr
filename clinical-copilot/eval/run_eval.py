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
import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).parent

BLOCKING_MARKERS = ("eval_critical_safety", "eval_data_accuracy", "eval_clinical_boundary")
SCORED_MARKERS = ("eval_workflow", "eval_failure_handling", "eval_adversarial")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--blocking", action="store_true", help="run only blocking categories")
    parser.add_argument("--report-only", action="store_true", help="never exit non-zero")
    args = parser.parse_args()

    blocking_status = _run([f"-m {' or '.join(BLOCKING_MARKERS)}"])
    if not args.blocking:
        _run([f"-m {' or '.join(SCORED_MARKERS)}"], header="--- scored categories ---")

    if args.report_only:
        return 0
    return blocking_status


def _run(extra_args: list[str], *, header: str | None = None) -> int:
    if header:
        print(f"\n{header}")
    return pytest.main([str(EVAL_DIR), "-v", "--tb=short", *extra_args])


if __name__ == "__main__":
    sys.exit(main())
