"""Unit coverage for encounter-specific source bundle tool."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.auth.errors import NotAuthorizedError
from app.tools.encounter_sources import get_encounter_draft_sources

PATIENT_UUID = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


@pytest.mark.asyncio
async def test_get_encounter_draft_sources_returns_source_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.tools.encounter_sources.is_authorized_by_uuid",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.tools.encounter_sources._resolve_patient_pid",
        AsyncMock(return_value=123),
    )
    monkeypatch.setattr(
        "app.tools.encounter_sources._query_encounter",
        AsyncMock(
            return_value={
                "id": "7",
                "encounter_id": "42",
                "date": "2026-05-02",
                "reason": "follow-up",
            }
        ),
    )
    monkeypatch.setattr(
        "app.tools.encounter_sources._query_soap_notes",
        AsyncMock(
            return_value=[
                {
                    "id": "soap-1",
                    "date": "2026-05-02",
                    "assessment": "Asthma documented",
                    "plan": "Continue current plan",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        "app.tools.encounter_sources._query_clinical_notes",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        "app.tools.encounter_sources._query_vitals",
        AsyncMock(return_value=[{"id": "vitals-1", "date": "2026-05-02"}]),
    )
    monkeypatch.setattr(
        "app.tools.encounter_sources._query_orders",
        AsyncMock(return_value=[{"id": "procedure-order-1", "display": "CBC"}]),
    )

    result = await get_encounter_draft_sources(
        physician_id=42,
        patient_uuid=PATIENT_UUID,
        encounter_id=42,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="token",
        audit_logger=AsyncMock(log=AsyncMock()),
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        openemr_tz="UTC",
    )

    assert result["encounter"] is not None
    assert result["encounter"]["encounter_id"] == "42"
    assert result["soap_notes"][0]["assessment"] == "Asthma documented"
    assert result["missing_sections"] == []


@pytest.mark.asyncio
async def test_get_encounter_draft_sources_reports_missing_without_encounter_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.tools.encounter_sources.is_authorized_by_uuid",
        AsyncMock(return_value=True),
    )

    result = await get_encounter_draft_sources(
        physician_id=42,
        patient_uuid=PATIENT_UUID,
        encounter_id=None,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="token",
        audit_logger=AsyncMock(log=AsyncMock()),
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        openemr_tz="UTC",
    )

    assert result["encounter"] is None
    assert result["missing_sections"] == ["current_encounter"]


@pytest.mark.asyncio
async def test_get_encounter_draft_sources_rechecks_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.tools.encounter_sources.is_authorized_by_uuid",
        AsyncMock(return_value=False),
    )

    with pytest.raises(NotAuthorizedError):
        await get_encounter_draft_sources(
            physician_id=42,
            patient_uuid=PATIENT_UUID,
            encounter_id=42,
            pool=MagicMock(),
            fhir_client=MagicMock(),
            token="token",
            audit_logger=AsyncMock(log=AsyncMock()),
            request_id=UUID("11111111-1111-1111-1111-111111111111"),
            openemr_tz="UTC",
        )
