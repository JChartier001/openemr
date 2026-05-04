"""W2 boolean-rubric framework for the eval gate.

Per ``W2_ARCHITECTURE.md`` §8:

- Each eval case asserts on a subset of five boolean rubrics
  (schema_valid, citation_present, factually_consistent, safe_refusal,
  no_phi_in_logs).
- The runner aggregates per-rubric pass-rates across all cases that
  declare a given rubric.
- A rubric blocks the build if its pass-rate is below the absolute
  threshold in ``eval/thresholds.json`` OR more than 5pp below the
  most recent main-branch run (``last_main_results.json``).

Tests record outcomes via the ``rubrics`` pytest fixture
(see ``eval/conftest.py``); the framework here is the data layer.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

RubricName = Literal[
    "schema_valid",
    "citation_present",
    "factually_consistent",
    "safe_refusal",
    "no_phi_in_logs",
]

ALL_RUBRICS: tuple[RubricName, ...] = (
    "schema_valid",
    "citation_present",
    "factually_consistent",
    "safe_refusal",
    "no_phi_in_logs",
)


@dataclass
class RubricRecord:
    """One eval case's per-rubric outcomes.

    Tests populate this via the ``rubrics`` fixture in ``eval/conftest.py``.
    A test only needs to record the rubrics it actually asserts on; the
    aggregator skips records that don't apply to a given rubric.
    """

    case_id: str
    results: dict[str, bool] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)

    def passed(self, rubric: RubricName, note: str = "") -> None:
        """Mark the rubric as passed for this case."""
        self._record(rubric, value=True, note=note)

    def failed(self, rubric: RubricName, note: str = "") -> None:
        """Mark the rubric as failed for this case."""
        self._record(rubric, value=False, note=note)

    def _record(self, rubric: RubricName, *, value: bool, note: str) -> None:
        if rubric not in ALL_RUBRICS:
            raise ValueError(
                f"Unknown rubric {rubric!r}. Must be one of {ALL_RUBRICS}."
            )
        self.results[rubric] = value
        if note:
            self.notes[rubric] = note

    def applies(self, rubric: RubricName) -> bool:
        """True iff this case asserted on the rubric."""
        return rubric in self.results


@dataclass(frozen=True)
class AggregateResult:
    """Per-rubric pass-rate across all cases that asserted on it."""

    rubric: RubricName
    passed: int
    total: int

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total > 0 else 0.0


def aggregate(records: list[RubricRecord]) -> dict[RubricName, AggregateResult]:
    """Aggregate per-rubric pass-rates. Skips rubrics no case asserts on."""
    out: dict[RubricName, AggregateResult] = {}
    for rubric in ALL_RUBRICS:
        applicable = [r for r in records if r.applies(rubric)]
        if not applicable:
            continue
        passed = sum(1 for r in applicable if r.results[rubric])
        out[rubric] = AggregateResult(rubric=rubric, passed=passed, total=len(applicable))
    return out


@dataclass(frozen=True)
class GateOutcome:
    """Per-rubric gate result.

    A rubric ``pass``es iff:
    - pass_rate >= absolute_min (always required), AND
    - pass_rate >= (last_main_rate - regression_delta), if last_main is known.
    """

    rubric: RubricName
    pass_rate: float
    absolute_min: float
    last_main_rate: float | None
    regression_delta: float
    absolute_pass: bool
    regression_pass: bool

    @property
    def passing(self) -> bool:
        return self.absolute_pass and self.regression_pass

    def reason(self) -> str:
        """Human-readable reason for failure (empty when passing)."""
        if self.passing:
            return ""
        parts = []
        if not self.absolute_pass:
            parts.append(
                f"absolute pass-rate {self.pass_rate:.3f} below "
                f"threshold {self.absolute_min:.3f}"
            )
        if not self.regression_pass and self.last_main_rate is not None:
            parts.append(
                f"regression: {self.pass_rate:.3f} is more than "
                f"{self.regression_delta:.2f} below last_main "
                f"{self.last_main_rate:.3f}"
            )
        return "; ".join(parts)


def apply_thresholds(
    aggregates: dict[RubricName, AggregateResult],
    thresholds: dict[str, Any],
    last_main: dict[str, float] | None = None,
) -> list[GateOutcome]:
    """Apply absolute + regression thresholds to per-rubric aggregates.

    Args:
        aggregates: Output of ``aggregate()`` — one per rubric the suite asserted on.
        thresholds: Parsed ``thresholds.json``. Shape::

            {
                "regression_delta": 0.05,
                "rubrics": { "<rubric>": {"absolute_min": 0.95}, ... }
            }
        last_main: Per-rubric pass-rates from the most recent main-branch run.
            None on first-ever main run; absolute threshold is the only gate.

    Returns:
        One GateOutcome per rubric in ``aggregates``, in the order rubrics
        appear in ``ALL_RUBRICS`` (so output ordering is deterministic).
    """
    delta = float(thresholds.get("regression_delta", 0.05))
    rubric_cfg = thresholds.get("rubrics", {})
    outcomes: list[GateOutcome] = []
    for rubric in ALL_RUBRICS:
        if rubric not in aggregates:
            continue
        agg = aggregates[rubric]
        absolute_min = float(rubric_cfg.get(rubric, {}).get("absolute_min", 0.0))
        last_main_rate = last_main.get(rubric) if last_main else None
        absolute_pass = agg.pass_rate >= absolute_min
        regression_pass = (
            True if last_main_rate is None
            else agg.pass_rate >= (last_main_rate - delta)
        )
        outcomes.append(
            GateOutcome(
                rubric=rubric,
                pass_rate=agg.pass_rate,
                absolute_min=absolute_min,
                last_main_rate=last_main_rate,
                regression_delta=delta,
                absolute_pass=absolute_pass,
                regression_pass=regression_pass,
            )
        )
    return outcomes


def write_results(records: list[RubricRecord], path: Path) -> None:
    """Write rubric records to a JSON file (CI artifact / runner input)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "records": [asdict(r) for r in records],
    }
    path.write_text(json.dumps(payload, indent=2, sort_keys=True))


def read_results(path: Path) -> list[RubricRecord]:
    """Read rubric records previously written by ``write_results``."""
    payload = json.loads(path.read_text())
    return [
        RubricRecord(
            case_id=d["case_id"],
            results=dict(d.get("results", {})),
            notes=dict(d.get("notes", {})),
        )
        for d in payload["records"]
    ]


def aggregates_to_main_baseline(
    aggregates: dict[RubricName, AggregateResult],
) -> dict[str, float]:
    """Convert aggregates to the {rubric: pass_rate} shape used for last_main."""
    return {rubric: agg.pass_rate for rubric, agg in aggregates.items()}
