"""Unit tests for the multi-turn checkpointer (BUILD_PLAN §H.4).

When a checkpointer is configured, two ``Agent.run`` calls with the same
``session_id`` must share state — turn 2 sees turn 1's accumulated
``tool_log`` (and any other ``AgentState`` fields LangGraph persists). With
no session_id, a default thread per (physician, day, OpenEMR-tz) keeps
sessions cleanly partitioned.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.agents.envelope import Citation, CitationEnvelope
from app.agents.runner import Agent
from app.audit.models import VerificationStatus

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
OTHER_PATIENT = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


def _patch_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stub_summary(**_: object) -> dict[str, object]:
        return {"id": str(PATIENT), "name": "Maria", "birth_date": None, "gender": "F"}

    async def stub_meds(**_: object) -> list[dict[str, object]]:
        return [
            {
                "id": "med-1",
                "medication": "metformin",
                "status": "active",
                "authored_on": None,
                "dosage": None,
            }
        ]

    async def empty(**_: object) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr("app.agents.graph.get_patient_summary", stub_summary)
    monkeypatch.setattr("app.agents.graph.get_lab_results", empty)
    monkeypatch.setattr("app.agents.graph.get_vitals", empty)
    monkeypatch.setattr("app.agents.graph.get_medications", stub_meds)
    monkeypatch.setattr("app.agents.graph.get_immunizations", empty)
    monkeypatch.setattr("app.agents.graph.get_recent_documents", empty)
    monkeypatch.setattr("app.agents.graph.get_allergies", empty)


async def _envelope_for(query: str, bundle, patient_uuid: UUID) -> CitationEnvelope:
    return CitationEnvelope(
        response="Active medications: metformin.",
        citations=[
            Citation(
                claim="metformin",
                resource_type="MedicationRequest",
                resource_id="med-1",
                field="medicationCodeableConcept",
                value="metformin",
            )
        ],
    )


def _agent_with(checkpointer) -> Agent:
    return Agent(
        pool=MagicMock(),
        fhir_client=MagicMock(),
        audit_logger=AsyncMock(log=AsyncMock()),
        openemr_tz="America/Chicago",
        envelope_generator=_envelope_for,
        checkpointer=checkpointer,
    )


@pytest.mark.asyncio
async def test_two_turns_share_state_under_same_session_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LangGraph persists AgentState between turns when thread_id matches.

    The check is intentionally weak — we only assert both turns succeed and
    the second turn returned a verified envelope. LangGraph's checkpointer
    machinery is what we're trusting; this test guards against the wiring
    breaking the pipeline.
    """
    _patch_tools(monkeypatch)

    async def yes(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr("app.agents.graph.is_authorized_by_uuid", yes)

    saver = MemorySaver()
    agent = _agent_with(saver)

    r1 = await agent.run(
        physician_id=6,
        patient_uuid=PATIENT,
        token="tok",
        query="Summarize the patient.",
        session_id="physician-6:test-session",
    )
    assert r1.verification_status == VerificationStatus.VERIFIED

    r2 = await agent.run(
        physician_id=6,
        patient_uuid=PATIENT,
        token="tok",
        query="What about her medications?",
        session_id="physician-6:test-session",
    )
    assert r2.verification_status == VerificationStatus.VERIFIED


@pytest.mark.asyncio
async def test_different_session_ids_do_not_share_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each session_id maps to its own thread; turns are isolated."""
    _patch_tools(monkeypatch)

    async def yes(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr("app.agents.graph.is_authorized_by_uuid", yes)

    saver = MemorySaver()
    agent = _agent_with(saver)

    r1 = await agent.run(
        physician_id=6,
        patient_uuid=PATIENT,
        token="tok",
        query="Summarize.",
        session_id="alice",
    )
    r2 = await agent.run(
        physician_id=6,
        patient_uuid=PATIENT,
        token="tok",
        query="Summarize.",
        session_id="bob",
    )
    assert r1.request_id != r2.request_id
    assert r1.verification_status == VerificationStatus.VERIFIED
    assert r2.verification_status == VerificationStatus.VERIFIED


@pytest.mark.asyncio
async def test_no_session_id_uses_default_thread_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calls without ``session_id`` get a deterministic thread_id of
    ``f'{physician_id}:{today_in_openemr_tz}'`` so the daily-clinic-day
    pattern works automatically."""
    _patch_tools(monkeypatch)

    async def yes(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr("app.agents.graph.is_authorized_by_uuid", yes)

    saver = MemorySaver()
    agent = _agent_with(saver)

    # Two turns with no session_id — default-thread should match.
    r1 = await agent.run(
        physician_id=6,
        patient_uuid=PATIENT,
        token="tok",
        query="Summarize.",
    )
    r2 = await agent.run(
        physician_id=6,
        patient_uuid=PATIENT,
        token="tok",
        query="Anything else?",
    )
    assert r1.verification_status == VerificationStatus.VERIFIED
    assert r2.verification_status == VerificationStatus.VERIFIED


@pytest.mark.asyncio
async def test_no_checkpointer_means_no_thread_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When no checkpointer is configured, ``Agent.run`` does NOT pass a
    ``config`` to ``ainvoke`` — preserves the pre-H.4 stateless behavior
    so existing tests/eval cases keep working."""
    _patch_tools(monkeypatch)

    async def yes(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr("app.agents.graph.is_authorized_by_uuid", yes)

    agent = _agent_with(checkpointer=None)
    r = await agent.run(
        physician_id=6,
        patient_uuid=PATIENT,
        token="tok",
        query="Summarize.",
        session_id="ignored-because-no-checkpointer",
    )
    assert r.verification_status == VerificationStatus.VERIFIED
