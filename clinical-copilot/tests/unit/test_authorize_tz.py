"""Unit tests for the OpenEMR-timezone math in app.auth.authorize.

Critical-correctness property from BUILD_PLAN.md §B.4: "today" is computed in
the OpenEMR-configured timezone, not the server clock and not UTC.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from app.auth.authorize import (
    is_authorized_by_uuid,
    reset_embedded_chart_patient,
    set_embedded_chart_patient,
    today_in_openemr_tz,
)

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
OTHER_PATIENT = UUID("a1a5ea3a-b5dc-4bc0-ba85-700db595a5c7")


def test_utc_input_central_timezone() -> None:
    """A UTC instant just past midnight in Chicago is still 'yesterday' in UTC."""
    # 2026-04-29 04:30 UTC == 2026-04-28 23:30 America/Chicago (CDT)
    instant = datetime(2026, 4, 29, 4, 30, tzinfo=UTC)
    assert today_in_openemr_tz("America/Chicago", now=instant) == date(2026, 4, 28)


def test_utc_input_after_chicago_midnight() -> None:
    """2026-04-29 06:00 UTC == 2026-04-29 01:00 Chicago — date rolls over."""
    instant = datetime(2026, 4, 29, 6, 0, tzinfo=UTC)
    assert today_in_openemr_tz("America/Chicago", now=instant) == date(2026, 4, 29)


def test_utc_timezone_passes_through() -> None:
    instant = datetime(2026, 4, 29, 12, 0, tzinfo=UTC)
    assert today_in_openemr_tz("UTC", now=instant) == date(2026, 4, 29)


def test_aware_input_in_target_zone() -> None:
    chicago = ZoneInfo("America/Chicago")
    instant = datetime(2026, 4, 28, 23, 59, tzinfo=chicago)
    assert today_in_openemr_tz("America/Chicago", now=instant) == date(2026, 4, 28)


def test_default_now_is_timezone_aware() -> None:
    """The implicit `now` path (no `now=` arg) returns a sensible date.

    Loose check — we just ensure the function returns *some* current date in
    the target zone without crashing on a non-aware datetime.
    """
    today = today_in_openemr_tz("America/Chicago")
    assert isinstance(today, date)


@pytest.mark.asyncio
async def test_embedded_chart_context_authorizes_exact_patient() -> None:
    token = set_embedded_chart_patient(PATIENT)
    try:
        assert await is_authorized_by_uuid(
            6,
            PATIENT,
            pool=object(),
            openemr_tz="UTC",
        )
    finally:
        reset_embedded_chart_patient(token)


@pytest.mark.asyncio
async def test_embedded_chart_context_rejects_other_patient_without_db_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_lookup(*_: object, **__: object) -> int | None:
        raise AssertionError("embedded chart context must not fall back to panel lookup")

    monkeypatch.setattr("app.auth.authorize._resolve_patient_pid", fail_lookup)
    token = set_embedded_chart_patient(PATIENT)
    try:
        assert not await is_authorized_by_uuid(
            6,
            OTHER_PATIENT,
            pool=object(),
            openemr_tz="UTC",
        )
    finally:
        reset_embedded_chart_patient(token)
