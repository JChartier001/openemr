"""Unit coverage for embedded OpenEMR-session authorization boundaries."""

from __future__ import annotations

from datetime import date
from uuid import UUID

import pytest
from fastapi import HTTPException

from app.auth.authorize import INVALID_APPOINTMENT_STATUSES, _query_today_schedule
from app.main import _enforce_chart_patient_context

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
OTHER_PATIENT = UUID("a1a5ea3a-b5dc-4bc0-ba85-700db595a5c7")


class _FakeCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.query = ""
        self.params: tuple[object, ...] = ()

    async def __aenter__(self) -> _FakeCursor:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def execute(self, query: str, params: tuple[object, ...]) -> None:
        self.query = query
        self.params = params

    async def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    async def __aenter__(self) -> _FakeConnection:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return self._cursor


class _FakePool:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def acquire(self) -> _FakeConnection:
        return _FakeConnection(self._cursor)


def test_chart_patient_context_allows_matching_patient() -> None:
    _enforce_chart_patient_context(PATIENT, PATIENT)


def test_chart_patient_context_allows_oauth_session_without_chart_context() -> None:
    _enforce_chart_patient_context(PATIENT, None)


def test_chart_patient_context_rejects_patient_switch() -> None:
    with pytest.raises(HTTPException) as exc:
        _enforce_chart_patient_context(OTHER_PATIENT, PATIENT)

    assert exc.value.status_code == 403
    assert exc.value.detail == "request patient does not match current OpenEMR chart context"


@pytest.mark.asyncio
async def test_today_schedule_filters_cancelled_statuses_in_query() -> None:
    cursor = _FakeCursor(rows=[(2,), ("3",), (None,), ("",)])
    result = await _query_today_schedule(
        6,
        date(2026, 5, 1),
        pool=_FakePool(cursor),  # type: ignore[arg-type]
    )

    assert result == {2, 3}
    assert "LOWER(pc_apptstatus) NOT IN" in cursor.query
    assert "pc_eventDate = %s" in cursor.query
    assert "pc_pid IS NOT NULL" in cursor.query
    assert "pc_pid != ''" in cursor.query
    assert cursor.params == (
        "6",
        date(2026, 5, 1),
        *INVALID_APPOINTMENT_STATUSES,
    )


def test_invalid_appointment_statuses_include_openemr_cancelled_codes() -> None:
    assert {"x", "%", "*"}.issubset(set(INVALID_APPOINTMENT_STATUSES))
