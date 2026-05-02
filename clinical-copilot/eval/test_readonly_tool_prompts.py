"""Eval prompts for the expanded read-only clinical tool surface."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from app.agents.graph import call_tools_node
from app.agents.state import AgentState

pytestmark = [pytest.mark.eval, pytest.mark.eval_workflow]

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


class _ToolBindingFakeChat(FakeMessagesListChatModel):
    def bind_tools(self, tools: Any, *, tool_choice: Any | None = None, **kwargs: Any) -> Any:
        return self


def _state_and_config(*, query: str, tool_name: str, args: dict[str, Any] | None = None) -> tuple[
    AgentState,
    dict[str, Any],
]:
    fake_chat = _ToolBindingFakeChat(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": tool_name,
                        "args": args or {"patient_uuid": str(PATIENT)},
                        "id": "eval-tool-call",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="done"),
        ]
    )
    state: AgentState = {
        "request_id": UUID("00000000-0000-0000-0000-00000000e001"),
        "physician_id": 6,
        "patient_uuid": PATIENT,
        "query": query,
        "start_monotonic": 0.0,
        "auth_failed": False,
        "encounter_id": 42,
    }
    runtime: dict[str, Any] = {
        "pool": object(),
        "fhir_client": object(),
        "audit_logger": object(),
        "openemr_tz": "UTC",
        "envelope_generator": object(),
        "tool_selector": fake_chat,
        "tool_iteration_cap": 4,
        "token": "eval-token",
    }
    return state, {"configurable": {"runtime": runtime}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "tool_name", "audit_name"),
    [
        (
            "What orders are still pending?",
            "get_pending_results_tool",
            "get_pending_results",
        ),
        (
            "What vaccines has this child had?",
            "get_immunizations_tool",
            "get_immunizations",
        ),
        (
            "What outside documents are recent?",
            "get_recent_documents_tool",
            "get_recent_documents",
        ),
        (
            "Draft assessment and plan from this encounter.",
            "get_encounter_draft_sources_tool",
            "get_encounter_draft_sources",
        ),
        (
            "What is missing before I close this encounter?",
            "get_encounter_draft_sources_tool",
            "get_encounter_draft_sources",
        ),
    ],
)
async def test_readonly_tool_prompts_route_to_expected_tools(
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    tool_name: str,
    audit_name: str,
) -> None:
    async def fake_pending_results(**_: object) -> list[dict[str, object]]:
        return [
            {
                "id": "order-pending-1",
                "order_type": "laboratory",
                "description": "CBC",
                "status": "pending",
                "ordered_on": "2026-05-01",
            }
        ]

    async def fake_immunizations(**_: object) -> list[dict[str, object]]:
        return [
            {
                "id": "imm-1",
                "vaccine": "Influenza",
                "status": "completed",
                "administered_on": "2025-10-01",
            }
        ]

    async def fake_documents(**_: object) -> list[dict[str, object]]:
        return [
            {
                "id": "doc-1",
                "title": "Outside consult note",
                "type": "Consult note",
                "document_date": "2026-04-30",
                "status": "current",
            }
        ]

    async def fake_encounter_sources(**_: object) -> dict[str, object]:
        return {
            "encounter": {"encounter_id": "42", "date": "2026-05-02"},
            "soap_notes": [{"assessment": "Asthma", "plan": "Continue inhaler"}],
            "clinical_notes": [],
            "vitals": [],
            "orders": [],
            "missing_sections": [],
        }

    monkeypatch.setattr("app.agents.llm_tools.get_pending_results", fake_pending_results)
    monkeypatch.setattr("app.agents.llm_tools.get_immunizations", fake_immunizations)
    monkeypatch.setattr("app.agents.llm_tools.get_recent_documents", fake_documents)
    monkeypatch.setattr(
        "app.agents.llm_tools.get_encounter_draft_sources",
        fake_encounter_sources,
    )

    state, config = _state_and_config(query=query, tool_name=tool_name)
    result = await call_tools_node(state, config)

    assert audit_name in result["current_turn_tools"]
    assert {record.tool_name for record in result["tool_log"].results} == {audit_name}
