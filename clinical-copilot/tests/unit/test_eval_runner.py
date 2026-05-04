"""Unit tests for eval/run_eval.py W2 rubric mechanics.

Exercises the pure aggregation + gating without invoking pytest. The
actual pytest plumbing (rubrics fixture, sessionfinish hook) is tested
indirectly via the regression-canary cases in C3.
"""

from __future__ import annotations

import json
from pathlib import Path

from eval.rubrics import RubricRecord, write_results
from eval.run_eval import _gate_outcomes_from_records

THRESHOLDS = {
    "regression_delta": 0.05,
    "rubrics": {
        "schema_valid": {"absolute_min": 1.0},
        "citation_present": {"absolute_min": 0.95},
    },
}


def _records_to_path(records: list[RubricRecord], path: Path) -> Path:
    write_results(records, path)
    return path


def _make(case_id: str, **rubric_results: bool) -> RubricRecord:
    rec = RubricRecord(case_id=case_id)
    for r, v in rubric_results.items():
        if v:
            rec.passed(r)  # type: ignore[arg-type]
        else:
            rec.failed(r)  # type: ignore[arg-type]
    return rec


def _write_thresholds(path: Path, thresholds: dict) -> Path:
    path.write_text(json.dumps(thresholds))
    return path


def test_gate_outcomes_all_pass(tmp_path: Path) -> None:
    records_path = _records_to_path(
        [
            _make("c1", schema_valid=True, citation_present=True),
            _make("c2", schema_valid=True, citation_present=True),
        ],
        tmp_path / "results.json",
    )
    thresholds_path = _write_thresholds(tmp_path / "th.json", THRESHOLDS)
    outcomes = _gate_outcomes_from_records(records_path, thresholds_path)
    assert all(o.passing for o in outcomes)


def test_gate_outcomes_absolute_threshold_fails(tmp_path: Path) -> None:
    """schema_valid threshold is 1.0; one failure trips it."""
    records_path = _records_to_path(
        [
            _make("c1", schema_valid=True),
            _make("c2", schema_valid=False),
        ],
        tmp_path / "results.json",
    )
    thresholds_path = _write_thresholds(tmp_path / "th.json", THRESHOLDS)
    outcomes = _gate_outcomes_from_records(records_path, thresholds_path)
    [schema_outcome] = outcomes
    assert not schema_outcome.passing
    assert schema_outcome.pass_rate == 0.5
    assert "absolute" in schema_outcome.reason()


def test_gate_outcomes_no_baseline_skips_regression_check(tmp_path: Path) -> None:
    records_path = _records_to_path(
        [_make("c1", schema_valid=True, citation_present=True)],
        tmp_path / "results.json",
    )
    thresholds_path = _write_thresholds(tmp_path / "th.json", THRESHOLDS)
    outcomes = _gate_outcomes_from_records(records_path, thresholds_path, baseline_path=None)
    for o in outcomes:
        assert o.last_main_rate is None
        assert o.regression_pass


def test_gate_outcomes_baseline_path_missing_treated_as_no_baseline(tmp_path: Path) -> None:
    """Pointing --baseline at a non-existent file should NOT fail; it
    should fall back to absolute-only gating with a warning."""
    records_path = _records_to_path(
        [_make("c1", schema_valid=True, citation_present=True)],
        tmp_path / "results.json",
    )
    thresholds_path = _write_thresholds(tmp_path / "th.json", THRESHOLDS)
    outcomes = _gate_outcomes_from_records(
        records_path,
        thresholds_path,
        baseline_path=tmp_path / "does-not-exist.json",
    )
    for o in outcomes:
        assert o.last_main_rate is None
        assert o.regression_pass


def test_gate_outcomes_baseline_aggregates_records(tmp_path: Path) -> None:
    """Baseline file is the previous run's records, NOT a pre-aggregated
    {rubric: rate}. Runner aggregates on the fly."""
    # Previous main run: 100% on schema_valid, 100% on citation_present
    baseline_records = [
        _make("c1", schema_valid=True, citation_present=True),
        _make("c2", schema_valid=True, citation_present=True),
    ]
    baseline_path = _records_to_path(baseline_records, tmp_path / "baseline.json")

    # This PR drops citation_present to 90% (more than 5pp below 100%)
    pr_records = [
        _make("c1", schema_valid=True, citation_present=True),
        _make("c2", schema_valid=True, citation_present=True),
        _make("c3", schema_valid=True, citation_present=True),
        _make("c4", schema_valid=True, citation_present=True),
        _make("c5", schema_valid=True, citation_present=True),
        _make("c6", schema_valid=True, citation_present=True),
        _make("c7", schema_valid=True, citation_present=True),
        _make("c8", schema_valid=True, citation_present=True),
        _make("c9", schema_valid=True, citation_present=True),
        _make("c10", schema_valid=True, citation_present=False),  # 1 fail of 10 = 90%
    ]
    pr_path = _records_to_path(pr_records, tmp_path / "pr.json")
    thresholds_path = _write_thresholds(tmp_path / "th.json", THRESHOLDS)

    outcomes = _gate_outcomes_from_records(
        pr_path, thresholds_path, baseline_path=baseline_path
    )
    by_rubric = {o.rubric: o for o in outcomes}
    assert by_rubric["schema_valid"].passing  # both 100%, no regression
    cit = by_rubric["citation_present"]
    assert cit.last_main_rate == 1.0
    assert cit.pass_rate == 0.9
    # 10pp drop > 5pp delta → fails the regression check.
    assert not cit.passing
    assert "regression" in cit.reason()
    # Note: 0.9 also fails the absolute_min of 0.95, so both gates fail.
    assert not cit.absolute_pass


def test_gate_outcomes_baseline_within_5pp_passes(tmp_path: Path) -> None:
    """Baseline 100%, current 96% → 4pp drop → passes regression (and
    absolute_min 0.95 too)."""
    baseline_path = _records_to_path(
        [_make(f"c{i}", citation_present=True) for i in range(10)],
        tmp_path / "baseline.json",
    )
    pr_records = [_make(f"c{i}", citation_present=True) for i in range(24)]
    pr_records.append(_make("c24", citation_present=False))  # 24/25 = 96%
    pr_path = _records_to_path(pr_records, tmp_path / "pr.json")
    thresholds_path = _write_thresholds(tmp_path / "th.json", THRESHOLDS)

    outcomes = _gate_outcomes_from_records(
        pr_path, thresholds_path, baseline_path=baseline_path
    )
    [cit] = [o for o in outcomes if o.rubric == "citation_present"]
    assert cit.pass_rate == 0.96
    assert cit.last_main_rate == 1.0
    assert cit.passing
