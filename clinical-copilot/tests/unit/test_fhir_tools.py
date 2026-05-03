"""Unit tests for the FHIR-backed tools.

Each tool is exercised for:
- Happy path: parses the relevant FHIR fields and returns clean structured data.
- Authorization fail: emits an audit event with failure_reason='not_authorized'
  and raises NotAuthorizedError without calling FHIR.

`is_authorized_by_uuid` is patched per-module since each tool imports it
directly. The audit logger is an AsyncMock; the FHIR client is real httpx
with respx-mocked routes.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import httpx
import pytest
import respx

from app.auth.errors import NotAuthorizedError
from app.tools.allergies import get_allergies
from app.tools.fhir_client import FHIRClient
from app.tools.immunizations import get_immunizations
from app.tools.lab_results import get_lab_results
from app.tools.medications import get_medications
from app.tools.patient_summary import get_patient_summary
from app.tools.vitals import get_vitals

BASE = "http://openemr/apis/default/fhir"
PATIENT_UUID = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
PHYSICIAN_ID = 6
REQUEST_ID = UUID("11111111-1111-1111-1111-111111111111")


def _audit_logger() -> AsyncMock:
    logger = AsyncMock()
    logger.log = AsyncMock()
    return logger


def _common_kwargs(http: httpx.AsyncClient) -> dict[str, object]:
    return {
        "physician_id": PHYSICIAN_ID,
        "patient_uuid": PATIENT_UUID,
        "pool": MagicMock(),
        "fhir_client": FHIRClient(BASE, http),
        "token": "tok",
        "audit_logger": _audit_logger(),
        "request_id": REQUEST_ID,
        "openemr_tz": "UTC",
    }


def _allow(monkeypatch: pytest.MonkeyPatch, module_path: str) -> None:
    async def yes(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(f"{module_path}.is_authorized_by_uuid", yes)


def _deny(monkeypatch: pytest.MonkeyPatch, module_path: str) -> None:
    async def no(*args: object, **kwargs: object) -> bool:
        return False

    monkeypatch.setattr(f"{module_path}.is_authorized_by_uuid", no)


# ---------- patient_summary --------------------------------------------------


@pytest.mark.asyncio
async def test_patient_summary_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch, "app.tools.patient_summary")
    async with respx.mock(base_url=BASE) as router:
        router.get(f"/Patient/{PATIENT_UUID}").mock(
            return_value=httpx.Response(
                200,
                json={
                    "resourceType": "Patient",
                    "id": str(PATIENT_UUID),
                    "name": [{"given": ["Maria"], "family": "Garcia"}],
                    "birthDate": "1968-04-12",
                    "gender": "female",
                },
            )
        )
        async with httpx.AsyncClient() as http:
            kwargs = _common_kwargs(http)
            result = await get_patient_summary(**kwargs)  # type: ignore[arg-type]
    assert result["name"] == "Maria Garcia"
    assert result["birth_date"] == "1968-04-12"
    assert result["gender"] == "female"
    kwargs["audit_logger"].log.assert_called_once()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_patient_summary_unauthorized_raises_and_audits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deny(monkeypatch, "app.tools.patient_summary")
    async with httpx.AsyncClient() as http:
        kwargs = _common_kwargs(http)
        with pytest.raises(NotAuthorizedError):
            await get_patient_summary(**kwargs)  # type: ignore[arg-type]
    audit_call = kwargs["audit_logger"].log.call_args  # type: ignore[attr-defined]
    event = audit_call.args[0]
    assert event.failure_reason == "not_authorized"
    assert event.tool_name == "get_patient_summary"


# ---------- lab_results ------------------------------------------------------


@pytest.mark.asyncio
async def test_lab_results_extracts_value_unit_date(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch, "app.tools.lab_results")
    async with respx.mock(base_url=BASE) as router:
        router.get("/Observation").mock(
            return_value=httpx.Response(
                200,
                json={
                    "resourceType": "Bundle",
                    "entry": [
                        {
                            "resource": {
                                "resourceType": "Observation",
                                "id": "obs-1",
                                "code": {
                                    "coding": [{"code": "4548-4", "display": "Hemoglobin A1c"}]
                                },
                                "valueQuantity": {"value": 8.4, "unit": "%"},
                                "effectiveDateTime": "2026-01-15T10:00:00Z",
                            }
                        }
                    ],
                },
            )
        )
        async with httpx.AsyncClient() as http:
            result = await get_lab_results(**_common_kwargs(http))  # type: ignore[arg-type]
    assert len(result) == 1
    assert result[0]["code"] == "4548-4"
    assert result[0]["value"] == "8.4"
    assert result[0]["unit"] == "%"
    assert result[0]["effective_date"] == "2026-01-15T10:00:00Z"


# ---------- vitals -----------------------------------------------------------


@pytest.mark.asyncio
async def test_vitals_handles_value_codeable_concept(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch, "app.tools.vitals")
    async with respx.mock(base_url=BASE) as router:
        router.get("/Observation").mock(
            return_value=httpx.Response(
                200,
                json={
                    "resourceType": "Bundle",
                    "entry": [
                        {
                            "resource": {
                                "id": "vit-1",
                                "code": {"text": "Smoking status"},
                                "valueCodeableConcept": {"coding": [{"display": "Never smoker"}]},
                            }
                        }
                    ],
                },
            )
        )
        async with httpx.AsyncClient() as http:
            result = await get_vitals(**_common_kwargs(http))  # type: ignore[arg-type]
    assert result[0]["value"] == "Never smoker"


# ---------- medications ------------------------------------------------------


@pytest.mark.asyncio
async def test_medications_extracts_codeable_concept_label(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch, "app.tools.medications")
    async with respx.mock(base_url=BASE) as router:
        router.get("/MedicationRequest").mock(
            return_value=httpx.Response(
                200,
                json={
                    "resourceType": "Bundle",
                    "entry": [
                        {
                            "resource": {
                                "id": "med-1",
                                "status": "active",
                                "authoredOn": "2025-09-12",
                                "medicationCodeableConcept": {
                                    "coding": [{"display": "Metformin 500 mg tablet"}]
                                },
                                "dosageInstruction": [{"text": "Take 1 tab BID"}],
                            }
                        }
                    ],
                },
            )
        )
        async with httpx.AsyncClient() as http:
            result = await get_medications(**_common_kwargs(http))  # type: ignore[arg-type]
    assert result[0]["medication"] == "Metformin 500 mg tablet"
    assert result[0]["status"] == "active"
    assert result[0]["dosage"] == "Take 1 tab BID"


@pytest.mark.asyncio
async def test_medications_passes_status_active_param(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defends against silent regressions in the status=active filter
    (key correctness property per ARCHITECTURE.md §6 + AUDIT.md §3.3)."""
    _allow(monkeypatch, "app.tools.medications")
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/MedicationRequest").mock(
            return_value=httpx.Response(200, json={"resourceType": "Bundle", "entry": []})
        )
        async with httpx.AsyncClient() as http:
            await get_medications(**_common_kwargs(http))  # type: ignore[arg-type]
        request = route.calls.last.request
        assert request.url.params["status"] == "active"
        assert request.url.params["patient"] == str(PATIENT_UUID)


# ---------- allergies --------------------------------------------------------


@pytest.mark.asyncio
async def test_allergies_extracts_substance_and_reaction(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch, "app.tools.allergies")
    async with respx.mock(base_url=BASE) as router:
        router.get("/AllergyIntolerance").mock(
            return_value=httpx.Response(
                200,
                json={
                    "resourceType": "Bundle",
                    "entry": [
                        {
                            "resource": {
                                "id": "all-1",
                                "code": {"coding": [{"display": "Penicillin"}]},
                                "criticality": "high",
                                "clinicalStatus": {"coding": [{"display": "Active"}]},
                                "reaction": [
                                    {"manifestation": [{"coding": [{"display": "Hives"}]}]}
                                ],
                            }
                        }
                    ],
                },
            )
        )
        async with httpx.AsyncClient() as http:
            result = await get_allergies(**_common_kwargs(http))  # type: ignore[arg-type]
    assert result[0]["substance"] == "Penicillin"
    assert result[0]["reaction"] == "Hives"
    assert result[0]["criticality"] == "high"


# ---------- immunizations ----------------------------------------------------


@pytest.mark.asyncio
async def test_immunizations_extracts_vaccine_status_and_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow(monkeypatch, "app.tools.immunizations")
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Immunization").mock(
            return_value=httpx.Response(
                200,
                json={
                    "resourceType": "Bundle",
                    "entry": [
                        {
                            "resource": {
                                "id": "imm-1",
                                "status": "completed",
                                "occurrenceDateTime": "2026-02-03T15:10:00Z",
                                "vaccineCode": {
                                    "coding": [{"code": "140", "display": "Influenza seasonal"}]
                                },
                            }
                        }
                    ],
                },
            )
        )
        async with httpx.AsyncClient() as http:
            result = await get_immunizations(**_common_kwargs(http))  # type: ignore[arg-type]
        request = route.calls.last.request
    assert request.url.params["patient"] == str(PATIENT_UUID)
    assert result[0]["id"] == "imm-1"
    assert result[0]["vaccine"] == "Influenza seasonal"
    assert result[0]["cvx_code"] == "140"
    assert result[0]["status"] == "completed"
    assert result[0]["administered_on"] == "2026-02-03"


@pytest.mark.asyncio
async def test_immunizations_unauthorized_raises_and_audits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deny(monkeypatch, "app.tools.immunizations")
    async with httpx.AsyncClient() as http:
        kwargs = _common_kwargs(http)
        with pytest.raises(NotAuthorizedError):
            await get_immunizations(**kwargs)  # type: ignore[arg-type]
    audit_call = kwargs["audit_logger"].log.call_args  # type: ignore[attr-defined]
    event = audit_call.args[0]
    assert event.failure_reason == "not_authorized"
    assert event.tool_name == "get_immunizations"
