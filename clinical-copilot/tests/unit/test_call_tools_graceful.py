"""Unit tests for graceful tool-failure degradation (BUILD_PLAN §H.3).

A FHIRError or NotAuthorizedError raised inside a Phase D tool must be
caught by ``call_tools_node`` and converted to a ``ToolGap``; the request
must still finish, with the partial bundle and gap notes flowing through
verification, the envelope generator, and the audit trail.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.agents.graph import call_tools_node
from app.agents.state import AgentState
from app.auth.errors import NotAuthorizedError
from app.tools.fhir_client import FHIRError

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


def _state_and_config(*, tool_selector=None) -> tuple[AgentState, dict]:
    """Per H.4 deps live in config.configurable.runtime, not in state."""
    runtime: dict = {
        "pool": MagicMock(),
        "fhir_client": MagicMock(),
        "audit_logger": AsyncMock(log=AsyncMock()),
        "openemr_tz": "UTC",
        "envelope_generator": AsyncMock(),
        "tool_selector": tool_selector,
        "tool_iteration_cap": 6,
        "token": "tok",
    }
    state: AgentState = {
        "request_id": UUID("00000000-0000-0000-0000-000000000001"),
        "physician_id": 6,
        "patient_uuid": PATIENT,
        # Non-summary query so the ReAct path still runs when tool_selector
        # is set (UC-1 fast path bypasses ReAct for summary intents).
        "query": "What is her latest A1C?",
        "start_monotonic": 0.0,
        "auth_failed": False,
    }
    return state, {"configurable": {"runtime": runtime}}


@pytest.mark.asyncio
async def test_fixed_sequence_records_gap_when_lab_results_5xxs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_summary(**_: object) -> dict[str, object]:
        return {"id": str(PATIENT), "name": "Maria", "birth_date": None, "gender": "F"}

    async def failing_labs(**_: object) -> list[dict[str, object]]:
        raise FHIRError("FHIR HTTP 503")

    async def empty(**_: object) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr("app.agents.graph.get_patient_summary", fake_summary)
    monkeypatch.setattr("app.agents.graph.get_lab_results", failing_labs)
    monkeypatch.setattr("app.agents.graph.get_vitals", empty)
    monkeypatch.setattr("app.agents.graph.get_medications", empty)
    monkeypatch.setattr("app.agents.graph.get_immunizations", empty)
    monkeypatch.setattr("app.agents.graph.get_recent_documents", empty)
    monkeypatch.setattr("app.agents.graph.get_allergies", empty)

    result = await call_tools_node(*_state_and_config(tool_selector=None))

    gaps = result["gaps"]
    assert len(gaps) == 1
    assert gaps[0].tool_name == "get_lab_results"
    assert gaps[0].reason == "FHIR HTTP 503"
    assert gaps[0].exception_class == "FHIRError"
    # Partial bundle: lab list is empty (default), other tools' data lands.
    bundle = result["bundle"]
    assert bundle.labs == []
    assert bundle.patient is not None
    # tool_log should NOT contain a successful CapturedToolResult for the
    # failed tool — that would let the verifier think labs were retrieved.
    log_tools = {r.tool_name for r in result["tool_log"].results}
    assert "get_lab_results" not in log_tools


@pytest.mark.asyncio
async def test_fixed_sequence_records_multiple_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_summary(**_: object) -> dict[str, object]:
        return {"id": str(PATIENT), "name": "Maria", "birth_date": None, "gender": "F"}

    async def fail_500(**_: object) -> list[dict[str, object]]:
        raise FHIRError("FHIR HTTP 500")

    async def empty(**_: object) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr("app.agents.graph.get_patient_summary", fake_summary)
    monkeypatch.setattr("app.agents.graph.get_lab_results", fail_500)
    monkeypatch.setattr("app.agents.graph.get_vitals", fail_500)
    monkeypatch.setattr("app.agents.graph.get_medications", empty)
    monkeypatch.setattr("app.agents.graph.get_immunizations", empty)
    monkeypatch.setattr("app.agents.graph.get_recent_documents", empty)
    monkeypatch.setattr("app.agents.graph.get_allergies", empty)

    result = await call_tools_node(*_state_and_config(tool_selector=None))

    gaps = result["gaps"]
    assert {g.tool_name for g in gaps} == {"get_lab_results", "get_vitals"}


@pytest.mark.asyncio
async def test_fixed_sequence_treats_not_authorized_as_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Per-tool authorization defense-in-depth — if a tool's auth check
    fails (e.g., a stale principal mid-request), degrade rather than
    crash. The graph-level authorize_node already gated the request."""

    async def fake_summary(**_: object) -> dict[str, object]:
        return {"id": str(PATIENT), "name": "Maria", "birth_date": None, "gender": "F"}

    async def auth_fails(**_: object) -> list[dict[str, object]]:
        raise NotAuthorizedError("stale token")

    async def empty(**_: object) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr("app.agents.graph.get_patient_summary", fake_summary)
    monkeypatch.setattr("app.agents.graph.get_lab_results", empty)
    monkeypatch.setattr("app.agents.graph.get_vitals", empty)
    monkeypatch.setattr("app.agents.graph.get_medications", auth_fails)
    monkeypatch.setattr("app.agents.graph.get_immunizations", empty)
    monkeypatch.setattr("app.agents.graph.get_recent_documents", empty)
    monkeypatch.setattr("app.agents.graph.get_allergies", empty)

    result = await call_tools_node(*_state_and_config(tool_selector=None))

    gaps = result["gaps"]
    assert len(gaps) == 1
    assert gaps[0].tool_name == "get_medications"
    assert gaps[0].reason == "not_authorized"


@pytest.mark.asyncio
async def test_react_loop_records_gap_when_a_tool_5xxs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The LLM picks medications and labs; labs raises FHIRError. The
    medications result lands in the bundle, labs becomes a gap."""
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage

    class _Bind(FakeMessagesListChatModel):
        def bind_tools(self, tools, *, tool_choice=None, **kwargs):
            return self

    async def fake_meds(**_: object) -> list[dict[str, object]]:
        return [
            {
                "id": "m1",
                "medication": "metformin",
                "status": "active",
                "authored_on": None,
                "dosage": None,
            }
        ]

    async def failing_labs(**_: object) -> list[dict[str, object]]:
        raise FHIRError("FHIR HTTP 503")

    monkeypatch.setattr("app.agents.llm_tools.get_medications", fake_meds)
    monkeypatch.setattr("app.agents.llm_tools.get_lab_results", failing_labs)
    monkeypatch.setattr("app.agents.llm_tools.get_vitals", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_allergies", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_patient_summary", AsyncMock(return_value=None))

    fake_chat = _Bind(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_medications_tool",
                        "args": {"patient_uuid": str(PATIENT)},
                        "id": "c1",
                        "type": "tool_call",
                    },
                    {
                        "name": "get_lab_results_tool",
                        "args": {"patient_uuid": str(PATIENT)},
                        "id": "c2",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="done"),
        ]
    )

    result = await call_tools_node(*_state_and_config(tool_selector=fake_chat))

    gaps = result["gaps"]
    assert len(gaps) == 1
    assert gaps[0].tool_name == "get_lab_results"
    assert gaps[0].reason == "FHIR HTTP 503"
    bundle = result["bundle"]
    assert bundle.medications and bundle.medications[0]["id"] == "m1"
    assert bundle.labs == []


@pytest.mark.asyncio
async def test_react_loop_records_gap_when_llm_call_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool-selection LLM raises (e.g., rate limit). Loop exits with a
    'tool_selector unavailable' gap, partial bundle preserved."""
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    class _Failing(FakeMessagesListChatModel):
        def bind_tools(self, tools, *, tool_choice=None, **kwargs):
            return self

        async def ainvoke(self, *args, **kwargs):
            raise RuntimeError("rate_limit")

    monkeypatch.setattr("app.agents.llm_tools.get_medications", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_lab_results", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_vitals", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_allergies", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_patient_summary", AsyncMock(return_value=None))

    result = await call_tools_node(*_state_and_config(tool_selector=_Failing(responses=[])))

    gaps = result["gaps"]
    assert len(gaps) == 1
    assert gaps[0].tool_name == "tool_selector"
    assert gaps[0].reason == "LLM unavailable"
    assert gaps[0].exception_class == "RuntimeError"
    assert not result.get("tool_iteration_cap_exceeded")
