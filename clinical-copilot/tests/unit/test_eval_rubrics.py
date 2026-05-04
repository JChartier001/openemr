"""Unit tests for the W2 rubric framework (eval/rubrics.py).

Exercises the data layer in isolation — no pytest-fixture / runner mechanics
yet, those land in C2.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.rubrics import (
    ALL_RUBRICS,
    AggregateResult,
    RubricRecord,
    aggregate,
    aggregates_to_main_baseline,
    apply_thresholds,
    read_results,
    write_results,
)

# -- RubricRecord -------------------------------------------------------------


def test_record_passed_failed_marks_results() -> None:
    rec = RubricRecord(case_id="case-1")
    rec.passed("schema_valid", note="lab passes Pydantic")
    rec.failed("citation_present", note="missing citation on row 2")
    assert rec.results == {"schema_valid": True, "citation_present": False}
    assert rec.notes == {
        "schema_valid": "lab passes Pydantic",
        "citation_present": "missing citation on row 2",
    }


def test_record_applies_returns_true_only_for_recorded() -> None:
    rec = RubricRecord(case_id="c")
    rec.passed("schema_valid")
    assert rec.applies("schema_valid") is True
    assert rec.applies("citation_present") is False


def test_record_unknown_rubric_rejected() -> None:
    rec = RubricRecord(case_id="c")
    with pytest.raises(ValueError, match="Unknown rubric"):
        rec.passed("invented_rubric")  # type: ignore[arg-type]


def test_record_notes_optional() -> None:
    rec = RubricRecord(case_id="c")
    rec.passed("safe_refusal")
    assert "safe_refusal" not in rec.notes


# -- aggregate ---------------------------------------------------------------


def test_aggregate_only_includes_rubrics_with_records() -> None:
    records = [
        _make("c1", schema_valid=True),
        _make("c2", schema_valid=False),
    ]
    agg = aggregate(records)
    assert set(agg.keys()) == {"schema_valid"}
    assert agg["schema_valid"].passed == 1
    assert agg["schema_valid"].total == 2
    assert agg["schema_valid"].pass_rate == 0.5


def test_aggregate_handles_partial_rubric_application() -> None:
    """Different cases assert on different rubrics — aggregator only counts
    cases that explicitly recorded a rubric."""
    records = [
        _make("c1", schema_valid=True, citation_present=True),
        _make("c2", schema_valid=True),  # didn't assert citation_present
        _make("c3", citation_present=False),
    ]
    agg = aggregate(records)
    assert agg["schema_valid"].total == 2
    assert agg["schema_valid"].passed == 2
    assert agg["citation_present"].total == 2
    assert agg["citation_present"].passed == 1


def test_aggregate_empty_records() -> None:
    assert aggregate([]) == {}


def test_aggregate_result_pass_rate_zero_when_no_data() -> None:
    """AggregateResult exposes pass_rate; empty -> 0.0 (no division-by-zero)."""
    a = AggregateResult(rubric="schema_valid", passed=0, total=0)
    assert a.pass_rate == 0.0


# -- apply_thresholds --------------------------------------------------------


THRESHOLDS = {
    "regression_delta": 0.05,
    "rubrics": {
        "schema_valid": {"absolute_min": 1.0},
        "citation_present": {"absolute_min": 0.95},
        "factually_consistent": {"absolute_min": 0.90},
    },
}


def test_apply_thresholds_passes_when_above_absolute() -> None:
    aggs = {
        "schema_valid": AggregateResult("schema_valid", 10, 10),
        "citation_present": AggregateResult("citation_present", 19, 20),
    }
    outcomes = apply_thresholds(aggs, THRESHOLDS)
    by_rubric = {o.rubric: o for o in outcomes}
    assert by_rubric["schema_valid"].passing
    assert by_rubric["citation_present"].passing


def test_apply_thresholds_fails_when_below_absolute() -> None:
    aggs = {"schema_valid": AggregateResult("schema_valid", 9, 10)}
    outcomes = apply_thresholds(aggs, THRESHOLDS)
    assert not outcomes[0].passing
    assert "absolute pass-rate" in outcomes[0].reason()


def test_apply_thresholds_passes_5pct_regression_when_above() -> None:
    aggs = {"citation_present": AggregateResult("citation_present", 95, 100)}
    last_main = {"citation_present": 0.97}  # current 0.95 vs main 0.97 → within 5pp
    outcomes = apply_thresholds(aggs, THRESHOLDS, last_main=last_main)
    assert outcomes[0].passing


def test_apply_thresholds_5pct_drop_exactly_passes_inclusive_boundary() -> None:
    """The architecture doc says 'more than 5%' — so an exactly-5pp drop
    still passes. Pinning the boundary so future implementations don't
    accidentally tighten it."""
    aggs = {"citation_present": AggregateResult("citation_present", 95, 100)}
    last_main = {"citation_present": 1.00}  # 0.95 vs main 1.00 → exactly 5pp drop
    outcomes = apply_thresholds(aggs, THRESHOLDS, last_main=last_main)
    assert outcomes[0].passing
    assert outcomes[0].regression_pass


def test_apply_thresholds_more_than_5pct_drop_fails_regression() -> None:
    """6pp drop is unambiguously 'more than 5pp' — must fail the regression gate."""
    aggs = {"citation_present": AggregateResult("citation_present", 94, 100)}
    last_main = {"citation_present": 1.00}  # 0.94 vs main 1.00 → 6pp drop
    outcomes = apply_thresholds(aggs, THRESHOLDS, last_main=last_main)
    assert not outcomes[0].passing
    assert not outcomes[0].regression_pass
    assert "regression" in outcomes[0].reason()


def test_apply_thresholds_no_baseline_only_uses_absolute() -> None:
    """First-ever main run: no last_main artifact → only absolute gate applies."""
    aggs = {"schema_valid": AggregateResult("schema_valid", 10, 10)}
    outcomes = apply_thresholds(aggs, THRESHOLDS, last_main=None)
    assert outcomes[0].passing
    assert outcomes[0].last_main_rate is None


def test_apply_thresholds_outcome_order_stable() -> None:
    """Output order must match ALL_RUBRICS so reports are deterministic."""
    aggs = {
        "factually_consistent": AggregateResult("factually_consistent", 9, 10),
        "schema_valid": AggregateResult("schema_valid", 10, 10),
        "citation_present": AggregateResult("citation_present", 19, 20),
    }
    outcomes = apply_thresholds(aggs, THRESHOLDS)
    order = [o.rubric for o in outcomes]
    assert order == ["schema_valid", "citation_present", "factually_consistent"]


def test_apply_thresholds_skips_rubrics_with_no_records() -> None:
    aggs = {"schema_valid": AggregateResult("schema_valid", 10, 10)}
    outcomes = apply_thresholds(aggs, THRESHOLDS)
    assert {o.rubric for o in outcomes} == {"schema_valid"}


def test_apply_thresholds_uses_default_threshold_for_unknown_rubric() -> None:
    """If a rubric appears in records but isn't in thresholds.json, treat
    its absolute_min as 0.0 — i.e., always-passing — so a new rubric can
    be added in code without breaking CI before thresholds.json is updated."""
    aggs = {"safe_refusal": AggregateResult("safe_refusal", 0, 5)}
    outcomes = apply_thresholds(aggs, THRESHOLDS)  # no safe_refusal entry in THRESHOLDS
    assert outcomes[0].absolute_pass  # 0.0 >= 0.0
    assert outcomes[0].passing


# -- JSON round-trip ---------------------------------------------------------


def test_write_then_read_results_round_trip(tmp_path: Path) -> None:
    records = [
        _make("c1", schema_valid=True, citation_present=True),
        _make("c2", schema_valid=False),
    ]
    out = tmp_path / "results.json"
    write_results(records, out)
    loaded = read_results(out)
    assert len(loaded) == 2
    assert loaded[0].case_id == "c1"
    assert loaded[0].results == {"schema_valid": True, "citation_present": True}
    assert loaded[1].results == {"schema_valid": False}


def test_write_results_creates_parent_directory(tmp_path: Path) -> None:
    out = tmp_path / "deep" / "nested" / "results.json"
    write_results([_make("c1", schema_valid=True)], out)
    assert out.exists()


def test_results_json_format_is_human_readable(tmp_path: Path) -> None:
    """File should be indented + sorted so diffs in CI artifacts are readable."""
    records = [_make("c1", schema_valid=True, note="ok")]
    out = tmp_path / "results.json"
    write_results(records, out)
    raw = out.read_text()
    assert "\n" in raw  # not minified
    parsed = json.loads(raw)
    assert "records" in parsed


def test_aggregates_to_main_baseline_shape() -> None:
    aggs = {
        "schema_valid": AggregateResult("schema_valid", 10, 10),
        "citation_present": AggregateResult("citation_present", 19, 20),
    }
    baseline = aggregates_to_main_baseline(aggs)
    assert baseline == {"schema_valid": 1.0, "citation_present": 0.95}


def test_all_rubrics_constant_matches_literal() -> None:
    """ALL_RUBRICS exists for runtime iteration; must stay in sync with the
    Literal type used in type-checking. We can't check the Literal at
    runtime, but we can pin the count + spelling to catch drift."""
    expected = {
        "schema_valid",
        "citation_present",
        "factually_consistent",
        "safe_refusal",
        "no_phi_in_logs",
    }
    assert set(ALL_RUBRICS) == expected


# -- helpers ------------------------------------------------------------------


def _make(case_id: str, *, note: str = "", **rubric_results: bool) -> RubricRecord:
    """Build a RubricRecord from kwargs: _make('c1', schema_valid=True, ...)."""
    rec = RubricRecord(case_id=case_id)
    for rubric, value in rubric_results.items():
        if value:
            rec.passed(rubric, note=note)  # type: ignore[arg-type]
        else:
            rec.failed(rubric, note=note)  # type: ignore[arg-type]
    return rec
