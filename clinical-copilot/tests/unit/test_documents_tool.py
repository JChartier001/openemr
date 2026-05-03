"""Unit coverage for read-only document metadata tool."""

from __future__ import annotations

from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.auth.errors import NotAuthorizedError
from app.tools.documents import get_recent_documents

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


def _document_rows() -> list[dict[str, object]]:
    return [
        {
            "id": 20,
            "uuid": PATIENT_UUID.bytes,
            "type": "file_url",
            "mimetype": "application/pdf",
            "date": datetime(2026, 4, 2, 14, 5),
            "docdate": date(2026, 4, 1),
            "name": "Outside cardiology consult",
            "encounter_id": 100,
            "category": "Medical Record",
        },
        {
            "id": 21,
            "uuid": None,
            "type": "blob",
            "mimetype": "image/png",
            "date": datetime(2026, 3, 1, 9, 0),
            "docdate": None,
            "name": "",
            "encounter_id": 0,
            "category": "Lab Report",
        },
    ]


@pytest.mark.asyncio
async def test_get_recent_documents_returns_metadata_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.tools.documents.is_authorized_by_uuid", AsyncMock(return_value=True))
    monkeypatch.setattr("app.tools.documents._resolve_patient_pid", AsyncMock(return_value=123))

    result = await get_recent_documents(
        physician_id=42,
        patient_uuid=PATIENT_UUID,
        pool=_Pool(_document_rows()),  # type: ignore[arg-type]
        fhir_client=MagicMock(),
        token="token",
        audit_logger=AsyncMock(log=AsyncMock()),
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        openemr_tz="UTC",
    )

    assert result[0]["title"] == "Outside cardiology consult"
    assert result[0]["category"] == "Medical Record"
    assert result[0]["mime_type"] == "application/pdf"
    assert result[0]["document_date"] == "2026-04-01"
    assert result[0]["created_on"] == "2026-04-02"
    assert result[0]["encounter_id"] == 100
    assert result[1]["id"] == "document-21"
    assert result[1]["title"] == "Lab Report"
    assert "document_data" not in result[0]
    assert "url" not in result[0]


@pytest.mark.asyncio
async def test_get_recent_documents_rechecks_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.tools.documents.is_authorized_by_uuid", AsyncMock(return_value=False))

    with pytest.raises(NotAuthorizedError):
        await get_recent_documents(
            physician_id=42,
            patient_uuid=PATIENT_UUID,
            pool=_Pool([]),  # type: ignore[arg-type]
            fhir_client=MagicMock(),
            token="token",
            audit_logger=AsyncMock(log=AsyncMock()),
            request_id=UUID("11111111-1111-1111-1111-111111111111"),
            openemr_tz="UTC",
        )
