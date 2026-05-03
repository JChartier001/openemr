"""Unit tests for the ReAct tool-selection loop in ``call_tools_node``
(BUILD_PLAN §H.2).

The loop relies on three things:

1. **LangChain @tool wrappers** that close over per-request deps.
2. A **chat model bound to those tools** (``bind_tools``) that returns
   ``AIMessage`` instances with ``tool_calls``.
3. The graph's **iteration cap** — exceeded → ``request_failed`` audit.

Production uses a real LLM. Tests use ``FakeMessagesListChatModel`` to
emit deterministic tool-call sequences.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from app.agents.graph import call_tools_node
from app.agents.runner import ToolBundle
from app.agents.state import AgentState

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


class _ToolBindingFakeChat(FakeMessagesListChatModel):
    """Fake chat model that satisfies ``bind_tools`` for tests.

    LangChain's stock ``FakeMessagesListChatModel`` raises NotImplementedError
    on ``bind_tools``. The canned-response approach doesn't need to inspect
    the bound tools, so we just return ``self`` and let the responses speak
    for themselves.
    """

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        return self


def _make_state_and_config(
    *, tool_selector, tool_iteration_cap: int = 6
) -> tuple[AgentState, dict]:
    """Build minimal AgentState + runnable config for ``call_tools_node``.

    Per H.4 deps live in ``config.configurable.runtime``, not in state, so
    the checkpointer doesn't try to msgpack-serialize them.
    """
    runtime: dict = {
        "pool": MagicMock(),
        "fhir_client": MagicMock(),
        "audit_logger": AsyncMock(log=AsyncMock()),
        "openemr_tz": "UTC",
        "envelope_generator": AsyncMock(),
        "tool_selector": tool_selector,
        "tool_iteration_cap": tool_iteration_cap,
        "token": "tok",
    }
    state: AgentState = {
        "request_id": UUID("00000000-0000-0000-0000-000000000001"),
        "physician_id": 6,
        "patient_uuid": PATIENT,
        "query": "What meds is she on?",
        "start_monotonic": 0.0,
        "auth_failed": False,
    }
    return state, {"configurable": {"runtime": runtime}}


@pytest.mark.asyncio
async def test_react_loop_invokes_only_tools_the_llm_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM picks just get_medications; tool_log must contain only that tool."""

    async def fake_meds(**_: object) -> list[dict[str, object]]:
        return [
            {
                "id": "med-1",
                "medication": "metformin",
                "status": "active",
                "authored_on": None,
                "dosage": None,
            }
        ]

    async def fake_other(**_: object) -> list[dict[str, object]]:  # pragma: no cover
        raise AssertionError("LLM did not request this tool — should not run")

    monkeypatch.setattr("app.agents.llm_tools.get_medications", fake_meds)
    monkeypatch.setattr("app.agents.llm_tools.get_lab_results", fake_other)
    monkeypatch.setattr("app.agents.llm_tools.get_vitals", fake_other)
    monkeypatch.setattr("app.agents.llm_tools.get_allergies", fake_other)
    monkeypatch.setattr("app.agents.llm_tools.get_patient_summary", fake_other)

    fake_chat = _ToolBindingFakeChat(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_medications_tool",
                        "args": {"patient_uuid": str(PATIENT)},
                        "id": "call_1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="done"),  # second turn: no tool_calls -> exit
        ]
    )

    state, config = _make_state_and_config(tool_selector=fake_chat)
    result = await call_tools_node(state, config)

    log = result["tool_log"]
    bundle = result["bundle"]
    tool_names = {r.tool_name for r in log.results}
    assert tool_names == {"get_medications"}, tool_names
    assert bundle.medications and bundle.medications[0]["id"] == "med-1"
    assert bundle.labs == [] and bundle.vitals == [] and bundle.allergies == []
    assert bundle.patient is None
    assert result["tool_iterations_used"] == 2
    assert not result.get("tool_iteration_cap_exceeded")


@pytest.mark.asyncio
async def test_react_loop_iterates_through_multiple_tool_call_rounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two rounds of tool calls; LLM exits on round 3."""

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

    async def fake_allergies(**_: object) -> list[dict[str, object]]:
        return [
            {
                "id": "a1",
                "substance": "Penicillin",
                "criticality": "high",
                "reaction": "Hives",
                "clinical_status": "Active",
            }
        ]

    monkeypatch.setattr("app.agents.llm_tools.get_medications", fake_meds)
    monkeypatch.setattr("app.agents.llm_tools.get_allergies", fake_allergies)
    monkeypatch.setattr("app.agents.llm_tools.get_lab_results", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_vitals", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_patient_summary", AsyncMock(return_value=None))

    fake_chat = _ToolBindingFakeChat(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_medications_tool",
                        "args": {"patient_uuid": str(PATIENT)},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_allergies_tool",
                        "args": {"patient_uuid": str(PATIENT)},
                        "id": "c2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="done"),
        ]
    )

    state, config = _make_state_and_config(tool_selector=fake_chat)
    result = await call_tools_node(state, config)

    tool_names = {r.tool_name for r in result["tool_log"].results}
    assert tool_names == {"get_medications", "get_allergies"}
    assert result["tool_iterations_used"] == 3


@pytest.mark.asyncio
async def test_react_loop_records_encounter_sources_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sources(**_: object) -> dict[str, object]:
        return {
            "encounter": {
                "id": "7",
                "encounter_id": "42",
                "date": "2026-05-02",
                "reason": "follow-up",
            },
            "soap_notes": [],
            "clinical_notes": [],
            "vitals": [],
            "orders": [],
            "missing_sections": ["assessment", "plan"],
        }

    monkeypatch.setattr("app.agents.llm_tools.get_encounter_draft_sources", fake_sources)

    fake_chat = _ToolBindingFakeChat(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_encounter_draft_sources_tool",
                        "args": {"patient_uuid": str(PATIENT)},
                        "id": "encounter_call",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="done"),
        ]
    )

    state, config = _make_state_and_config(tool_selector=fake_chat)
    state["encounter_id"] = 42
    result = await call_tools_node(state, config)

    assert result["bundle"].encounter_sources["encounter"]["encounter_id"] == "42"
    assert {r.tool_name for r in result["tool_log"].results} == {
        "get_encounter_draft_sources"
    }


@pytest.mark.asyncio
async def test_react_loop_can_inspect_prior_source_section() -> None:
    fake_chat = _ToolBindingFakeChat(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_source_section_tool",
                        "args": {"section": "medications"},
                        "id": "source_call",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="done"),
        ]
    )

    state, config = _make_state_and_config(tool_selector=fake_chat)
    state["bundle"] = ToolBundle(
        patient=None,
        labs=[],
        vitals=[],
        medications=[
            {
                "id": "med-1",
                "medication": "albuterol",
                "status": "active",
                "authored_on": "2026-05-01",
                "dosage": None,
            }
        ],
        allergies=[],
    )
    result = await call_tools_node(state, config)

    assert result["bundle"].medications[0]["id"] == "med-1"
    assert {r.tool_name for r in result["tool_log"].results} == {"get_source_section"}


@pytest.mark.asyncio
async def test_react_loop_hits_iteration_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM keeps requesting tools past the cap → cap_exceeded set."""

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

    monkeypatch.setattr("app.agents.llm_tools.get_medications", fake_meds)
    monkeypatch.setattr("app.agents.llm_tools.get_lab_results", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_vitals", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_allergies", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_patient_summary", AsyncMock(return_value=None))

    # FakeMessagesListChatModel cycles through responses; each iteration gets
    # one with tool_calls so the loop never exits on its own.
    looping_call = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "get_medications_tool",
                "args": {"patient_uuid": str(PATIENT)},
                "id": "c",
                "type": "tool_call",
            }
        ],
    )
    fake_chat = _ToolBindingFakeChat(responses=[looping_call] * 10)

    state, config = _make_state_and_config(tool_selector=fake_chat, tool_iteration_cap=3)
    result = await call_tools_node(state, config)

    assert result["tool_iteration_cap_exceeded"] is True
    assert result["tool_iterations_used"] == 3


@pytest.mark.asyncio
async def test_react_loop_zero_tool_calls_returns_empty_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM responds without any tool_calls → loop exits, empty bundle."""
    monkeypatch.setattr("app.agents.llm_tools.get_medications", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_lab_results", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_vitals", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_allergies", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agents.llm_tools.get_patient_summary", AsyncMock(return_value=None))

    fake_chat = _ToolBindingFakeChat(responses=[AIMessage(content="hi")])
    state, config = _make_state_and_config(tool_selector=fake_chat)
    result = await call_tools_node(state, config)

    assert result["tool_log"].results == []
    assert result["bundle"].patient is None
    assert result["tool_iterations_used"] == 1
    assert not result.get("tool_iteration_cap_exceeded")


@pytest.mark.asyncio
async def test_fixed_sequence_path_runs_when_no_tool_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No tool_selector configured → falls back to fan-out (every tool runs)."""
    calls: list[str] = []

    async def record_summary(**_: object) -> dict[str, object]:
        calls.append("summary")
        return {"id": str(PATIENT), "name": "Maria", "birth_date": None, "gender": "F"}

    async def record_meds(**_: object) -> list[dict[str, object]]:
        calls.append("meds")
        return []

    async def record_other(**_: object) -> list[dict[str, object]]:
        calls.append("other")
        return []

    monkeypatch.setattr("app.agents.graph.get_patient_summary", record_summary)
    monkeypatch.setattr("app.agents.graph.get_medications", record_meds)
    monkeypatch.setattr("app.agents.graph.get_lab_results", record_other)
    monkeypatch.setattr("app.agents.graph.get_vitals", record_other)
    monkeypatch.setattr("app.agents.graph.get_immunizations", record_other)
    monkeypatch.setattr("app.agents.graph.get_recent_documents", record_other)
    monkeypatch.setattr("app.agents.graph.get_allergies", record_other)

    state, config = _make_state_and_config(tool_selector=None)
    result = await call_tools_node(state, config)

    # All fixed-sequence tools fan out
    assert "summary" in calls and "meds" in calls and calls.count("other") == 5
    tool_names = {r.tool_name for r in result["tool_log"].results}
    assert tool_names == {
        "get_patient_summary",
        "get_lab_results",
        "get_vitals",
        "get_medications",
        "get_immunizations",
        "get_recent_documents",
        "get_allergies",
    }
