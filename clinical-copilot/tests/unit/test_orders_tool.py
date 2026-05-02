"""Unit coverage for read-only order tools."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.auth.errors import NotAuthorizedError
from app.tools.orders import get_pending_results, get_recent_orders

PATIENT_UUID = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


class _Cursor:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    async def __aenter__(self) -> _Cursor:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def execute(self, *_: object) -> None:
        return None

    async def fetchall(self) -> list[dict[str, object]]:
        return self.rows


class _Connection:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    async def __aenter__(self) -> _Connection:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def cursor(self, *_: object) -> _Cursor:
        return _Cursor(self.rows)


class _Pool:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    def acquire(self) -> _Connection:
        return _Connection(self.rows)


def _order_rows() -> list[dict[str, object]]:
    return [
        {
            "procedure_order_id": 10,
            "uuid": PATIENT_UUID.bytes,
            "provider_id": 42,
            "encounter_id": 100,
            "date_ordered": datetime(2026, 5, 1, 9, 30),
            "order_status": "pending",
            "procedure_order_type": "laboratory_test",
            "procedure_code": "4548-4",
            "display": "Hemoglobin A1c",
            "result_status": "",
            "result_count": 0,
        },
        {
            "procedure_order_id": 11,
            "uuid": None,
            "provider_id": 42,
            "encounter_id": 101,
            "date_ordered": datetime(2026, 4, 30, 8, 0),
            "order_status": "complete",
            "procedure_order_type": "laboratory_test",
            "procedure_code": "CBC",
            "display": "Complete blood count",
            "result_status": "complete",
            "result_count": 3,
        },
    ]


@pytest.mark.asyncio
async def test_get_recent_orders_returns_source_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.tools.orders.is_authorized_by_uuid", AsyncMock(return_value=True))
    monkeypatch.setattr("app.tools.orders._resolve_patient_pid", AsyncMock(return_value=123))

    result = await get_recent_orders(
        physician_id=42,
        patient_uuid=PATIENT_UUID,
        pool=_Pool(_order_rows()),  # type: ignore[arg-type]
        fhir_client=MagicMock(),
        token="token",
        audit_logger=AsyncMock(log=AsyncMock()),
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        openemr_tz="UTC",
    )

    assert result[0]["display"] == "Hemoglobin A1c"
    assert result[0]["ordered_on"] == "2026-05-01"
    assert result[0]["status"] == "pending"
    assert result[1]["id"] == "procedure-order-11"


@pytest.mark.asyncio
async def test_get_pending_results_filters_completed_orders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.tools.orders.is_authorized_by_uuid", AsyncMock(return_value=True))
    monkeypatch.setattr("app.tools.orders._resolve_patient_pid", AsyncMock(return_value=123))

    result = await get_pending_results(
        physician_id=42,
        patient_uuid=PATIENT_UUID,
        pool=_Pool(_order_rows()),  # type: ignore[arg-type]
        fhir_client=MagicMock(),
        token="token",
        audit_logger=AsyncMock(log=AsyncMock()),
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        openemr_tz="UTC",
    )

    assert [order["display"] for order in result] == ["Hemoglobin A1c"]


@pytest.mark.asyncio
async def test_get_recent_orders_rechecks_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.tools.orders.is_authorized_by_uuid", AsyncMock(return_value=False))

    with pytest.raises(NotAuthorizedError):
        await get_recent_orders(
            physician_id=42,
            patient_uuid=PATIENT_UUID,
            pool=_Pool([]),  # type: ignore[arg-type]
            fhir_client=MagicMock(),
            token="token",
            audit_logger=AsyncMock(log=AsyncMock()),
            request_id=UUID("11111111-1111-1111-1111-111111111111"),
            openemr_tz="UTC",
        )
