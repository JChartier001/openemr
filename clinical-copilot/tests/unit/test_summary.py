"""Unit coverage for deterministic auto-summary generation."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.auth.bootstrap import OPENEMR_SESSION_TOKEN
from app.summary import build_patient_summary

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


async def _yes(*_: object, **__: object) -> bool:
    return True


async def _patient(*_: object, **__: object) -> dict[str, object]:
    return {
        "id": str(PATIENT),
        "name": "Maria Garcia",
        "birth_date": "1968-04-12",
        "gender": "Female",
    }


async def _meds(*_: object, **__: object) -> list[dict[str, object]]:
    return [{"id": "med-1", "medication": "metformin", "status": "active"}]


async def _empty(*_: object, **__: object) -> list[dict[str, object]]:
    return []


async def _labs(*_: object, **__: object) -> list[dict[str, object]]:
    return [
        {
            "id": "lab-1",
            "code": "4548-4",
            "display": "Hemoglobin A1c",
            "value": "7.2",
            "unit": "%",
            "effective_date": "2026-04-25",
        }
    ]


async def _conditions(*_: object, **__: object) -> list[dict[str, object]]:
    return [{"id": "condition-1", "display": "type 2 diabetes"}]


async def _encounters(*_: object, **__: object) -> list[dict[str, object]]:
    return [{"id": "encounter-1", "reason": "cough", "period_start": "2026-04-30"}]


async def _clinical_notes(*_: object, **__: object) -> list[dict[str, object]]:
    return [
        {
            "id": "note-1",
            "date": "2026-04-30",
            "type_display": "SOAP note",
            "subjective": "Cough and fever",
            "objective": "Temp 101",
            "assessment": "Viral URI",
            "plan": "Supportive care",
        }
    ]


@pytest.mark.asyncio
async def test_summary_returns_structured_data_and_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.summary.is_authorized_by_uuid", _yes)
    monkeypatch.setattr("app.summary.get_patient_summary", _patient)
    monkeypatch.setattr("app.summary.get_medications", _meds)
    monkeypatch.setattr("app.summary.get_allergies", _empty)
    monkeypatch.setattr("app.summary.get_lab_results", _empty)
    monkeypatch.setattr("app.summary.get_vitals", _empty)
    monkeypatch.setattr("app.summary.get_conditions", _conditions)
    monkeypatch.setattr("app.summary.get_encounters", _encounters)
    monkeypatch.setattr("app.summary.get_clinical_notes", _clinical_notes)

    result = await build_patient_summary(
        physician_id=6,
        patient_uuid=PATIENT,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="tok",
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
    )

    assert result["source_status"] == "complete"
    assert result["summary"]["patient"]["name"] == "Maria Garcia"
    assert result["summary"]["narrative"].startswith("Maria Garcia is a")
    assert "type 2 diabetes" in result["summary"]["narrative"]
    assert "chief complaint/reason was cough" in result["summary"]["narrative"]
    assert result["summary"]["last_visit"]["date"] == "2026-04-30"
    assert result["summary"]["last_visit"]["source"] == "clinical_note"
    assert "Assessment: Viral URI" in result["summary"]["last_visit"]["summary"]
    assert result["summary"]["active_medications"][0]["medication"] == "metformin"
    assert {
        "section": "medications",
        "resource_type": "MedicationRequest",
        "resource_id": "med-1",
    } in result["citations"]


@pytest.mark.asyncio
async def test_openemr_session_summary_includes_readonly_db_labs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def pid_for_summary(*_: object, **__: object) -> int:
        return 123

    monkeypatch.setattr("app.summary._resolve_patient_pid_for_summary", pid_for_summary)
    monkeypatch.setattr("app.summary._db_patient", _patient)
    monkeypatch.setattr("app.summary._db_medications", _meds)
    monkeypatch.setattr("app.summary._db_list_items", _empty)
    monkeypatch.setattr("app.summary._db_labs", _labs)
    monkeypatch.setattr("app.summary._db_encounters", _encounters)
    monkeypatch.setattr("app.summary._db_clinical_notes", _clinical_notes)
    monkeypatch.setattr("app.summary._db_vitals", _empty)

    result = await build_patient_summary(
        physician_id=6,
        patient_uuid=PATIENT,
        pool=MagicMock(),
        fhir_client=None,
        token=OPENEMR_SESSION_TOKEN,
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
    )

    assert result["source_status"] == "complete"
    assert result["summary"]["recent_labs"] == [
        {
            "id": "lab-1",
            "code": "4548-4",
            "display": "Hemoglobin A1c",
            "value": "7.2",
            "unit": "%",
            "effective_date": "2026-04-25",
        }
    ]
    assert {
        "section": "labs",
        "resource_type": "Observation",
        "resource_id": "lab-1",
    } in result["citations"]


@pytest.mark.asyncio
async def test_summary_records_gap_when_tool_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.summary.is_authorized_by_uuid", _yes)
    monkeypatch.setattr("app.summary.get_patient_summary", _patient)
    monkeypatch.setattr("app.summary.get_medications", _meds)
    monkeypatch.setattr("app.summary.get_allergies", _empty)
    monkeypatch.setattr(
        "app.summary.get_lab_results",
        AsyncMock(side_effect=RuntimeError("FHIR HTTP 503")),
    )
    monkeypatch.setattr("app.summary.get_vitals", _empty)
    monkeypatch.setattr("app.summary.get_conditions", _empty)
    monkeypatch.setattr("app.summary.get_encounters", _empty)
    monkeypatch.setattr("app.summary.get_clinical_notes", _empty)

    result = await build_patient_summary(
        physician_id=6,
        patient_uuid=PATIENT,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="tok",
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
    )

    assert result["source_status"] == "partial"
    assert result["summary"]["recent_labs"] == []
    assert result["gaps"][0]["section"] == "labs"
    assert result["gaps"][0]["reason"] == "source unavailable"


@pytest.mark.asyncio
async def test_summary_last_visit_falls_back_to_structured_encounter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.summary.is_authorized_by_uuid", _yes)
    monkeypatch.setattr("app.summary.get_patient_summary", _patient)
    monkeypatch.setattr("app.summary.get_medications", _empty)
    monkeypatch.setattr("app.summary.get_allergies", _empty)
    monkeypatch.setattr("app.summary.get_lab_results", _empty)
    monkeypatch.setattr("app.summary.get_vitals", _empty)
    monkeypatch.setattr("app.summary.get_conditions", _empty)
    monkeypatch.setattr("app.summary.get_encounters", _encounters)
    monkeypatch.setattr("app.summary.get_clinical_notes", _empty)

    result = await build_patient_summary(
        physician_id=6,
        patient_uuid=PATIENT,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="tok",
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
    )

    assert result["summary"]["last_visit"]["source"] == "encounter"
    assert result["summary"]["last_visit"]["summary"] == "Reason: cough"


@pytest.mark.asyncio
async def test_summary_handles_empty_medications_and_allergies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.summary.is_authorized_by_uuid", _yes)
    monkeypatch.setattr("app.summary.get_patient_summary", _patient)
    monkeypatch.setattr("app.summary.get_medications", _empty)
    monkeypatch.setattr("app.summary.get_allergies", _empty)
    monkeypatch.setattr("app.summary.get_lab_results", _empty)
    monkeypatch.setattr("app.summary.get_vitals", _empty)
    monkeypatch.setattr("app.summary.get_conditions", _conditions)
    monkeypatch.setattr("app.summary.get_encounters", _encounters)
    monkeypatch.setattr("app.summary.get_clinical_notes", _clinical_notes)

    result = await build_patient_summary(
        physician_id=6,
        patient_uuid=PATIENT,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="tok",
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
    )

    assert result["source_status"] == "complete"
    assert result["summary"]["active_medications"] == []
    assert result["summary"]["allergies"] == []
    assert (
        "Current medications include no active medications returned"
        in result["summary"]["narrative"]
    )
    assert "Allergies include no allergies returned" in result["summary"]["narrative"]


@pytest.mark.asyncio
async def test_summary_handles_empty_note_with_encounter_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def empty_note(**_: object) -> list[dict[str, object]]:
        return [{"id": "note-1", "date": "2026-04-30", "type_display": "SOAP note"}]

    monkeypatch.setattr("app.summary.is_authorized_by_uuid", _yes)
    monkeypatch.setattr("app.summary.get_patient_summary", _patient)
    monkeypatch.setattr("app.summary.get_medications", _empty)
    monkeypatch.setattr("app.summary.get_allergies", _empty)
    monkeypatch.setattr("app.summary.get_lab_results", _empty)
    monkeypatch.setattr("app.summary.get_vitals", _empty)
    monkeypatch.setattr("app.summary.get_conditions", _empty)
    monkeypatch.setattr("app.summary.get_encounters", _encounters)
    monkeypatch.setattr("app.summary.get_clinical_notes", empty_note)

    result = await build_patient_summary(
        physician_id=6,
        patient_uuid=PATIENT,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="tok",
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
    )

    assert result["source_status"] == "complete"
    assert result["summary"]["last_visit"]["source"] == "encounter"
    assert result["summary"]["last_visit"]["summary"] == "Reason: cough"
    assert result["summary"]["last_visit"]["note"] == {
        "id": "note-1",
        "date": "2026-04-30",
        "type_display": "SOAP note",
    }


@pytest.mark.asyncio
async def test_summary_handles_missing_last_encounter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.summary.is_authorized_by_uuid", _yes)
    monkeypatch.setattr("app.summary.get_patient_summary", _patient)
    monkeypatch.setattr("app.summary.get_medications", _empty)
    monkeypatch.setattr("app.summary.get_allergies", _empty)
    monkeypatch.setattr("app.summary.get_lab_results", _empty)
    monkeypatch.setattr("app.summary.get_vitals", _empty)
    monkeypatch.setattr("app.summary.get_conditions", _conditions)
    monkeypatch.setattr("app.summary.get_encounters", _empty)
    monkeypatch.setattr("app.summary.get_clinical_notes", _clinical_notes)

    result = await build_patient_summary(
        physician_id=6,
        patient_uuid=PATIENT,
        pool=MagicMock(),
        fhir_client=MagicMock(),
        token="tok",
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
    )

    assert result["source_status"] == "complete"
    assert result["summary"]["last_visit"] is None
    assert "chief complaint/reason" not in result["summary"]["narrative"]
