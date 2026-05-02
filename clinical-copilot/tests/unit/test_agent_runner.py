"""Unit tests for the Agent runner.

Mocks the tool functions and authorization so the runner is exercised in
isolation. The envelope generator is injected directly, so the LLM is never
called.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.agents.envelope import Citation, CitationEnvelope
from app.agents.runner import Agent
from app.audit.models import VerificationStatus
from app.auth.errors import NotAuthorizedError

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


async def _stub_summary(**_: object) -> dict[str, object]:
    return {"id": str(PATIENT), "name": "Maria Garcia", "birth_date": None, "gender": "female"}


async def _empty_list(**_: object) -> list[dict[str, object]]:
    return []


async def _stub_meds(**_: object) -> list[dict[str, object]]:
    return [
        {
            "id": "med-1",
            "medication": "metformin",
            "status": "active",
            "authored_on": None,
            "dosage": None,
        }
    ]


async def _stub_allergies(**_: object) -> list[dict[str, object]]:
    return [
        {
            "id": "all-1",
            "substance": "Penicillin",
            "criticality": "high",
            "reaction": "Hives",
            "clinical_status": "Active",
        }
    ]


def _patch_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.agents.graph.get_patient_summary", _stub_summary)
    monkeypatch.setattr("app.agents.graph.get_lab_results", _empty_list)
    monkeypatch.setattr("app.agents.graph.get_vitals", _empty_list)
    monkeypatch.setattr("app.agents.graph.get_medications", _stub_meds)
    monkeypatch.setattr("app.agents.graph.get_immunizations", _empty_list)
    monkeypatch.setattr("app.agents.graph.get_recent_documents", _empty_list)
    monkeypatch.setattr("app.agents.graph.get_allergies", _stub_allergies)


def _build_agent(envelope_generator) -> Agent:
    return Agent(
        pool=MagicMock(),
        fhir_client=MagicMock(),
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="UTC",
        envelope_generator=envelope_generator,
    )


@pytest.mark.asyncio
async def test_run_returns_verified_envelope_when_citations_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_tools(monkeypatch)

    async def yes(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr("app.agents.graph.is_authorized_by_uuid", yes)

    async def envelope_gen(query, bundle, patient_uuid):
        return CitationEnvelope(
            response="Active medication: metformin. Allergy: Penicillin (Hives).",
            citations=[
                Citation(
                    claim="metformin",
                    resource_type="MedicationRequest",
                    resource_id="med-1",
                    field="medicationCodeableConcept",
                    value="metformin",
                ),
                Citation(
                    claim="Penicillin allergy",
                    resource_type="AllergyIntolerance",
                    resource_id="all-1",
                    field="code.coding[0].display",
                    value="Penicillin Hives",
                ),
            ],
        )

    agent = _build_agent(envelope_gen)
    result = await agent.run(physician_id=6, patient_uuid=PATIENT, token="tok", query="Summarize.")
    assert result.verification_status == VerificationStatus.VERIFIED
    assert "metformin" in result.response


@pytest.mark.asyncio
async def test_run_returns_fallback_when_envelope_fails_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_tools(monkeypatch)

    async def yes(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr("app.agents.graph.is_authorized_by_uuid", yes)

    async def hallucinating(query, bundle, patient_uuid):
        # cites a resource that wasn't retrieved -> source-existence fail
        return CitationEnvelope(
            response="A1C is 8.4.",
            citations=[
                Citation(
                    claim="A1C is 8.4",
                    resource_type="Observation",
                    resource_id="obs-DOES-NOT-EXIST",
                    field="valueQuantity.value",
                    value="8.4",
                )
            ],
        )

    agent = _build_agent(hallucinating)
    result = await agent.run(
        physician_id=6, patient_uuid=PATIENT, token="tok", query="What's the A1C?"
    )
    assert result.verification_status == VerificationStatus.BLOCKED
    assert "couldn't verify" in result.response
    assert any("obs-DOES-NOT-EXIST" in r for r in result.failure_reasons)


@pytest.mark.asyncio
async def test_run_raises_not_authorized_for_unrelated_patient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_tools(monkeypatch)

    async def no(*_: object, **__: object) -> bool:
        return False

    monkeypatch.setattr("app.agents.graph.is_authorized_by_uuid", no)

    async def envelope_gen(query, bundle, patient_uuid):  # pragma: no cover
        raise AssertionError("envelope generator must not run when unauthorized")

    agent = _build_agent(envelope_gen)
    with pytest.raises(NotAuthorizedError):
        await agent.run(physician_id=6, patient_uuid=PATIENT, token="tok", query="Summarize.")
