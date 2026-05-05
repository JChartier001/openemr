"""Unit tests for the W2 Supervisor.

Mocks the chat model — the real LLM call is exercised only in the
end-to-end eval cases (Phase G4).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.agents.supervisor import (
    RoutingDecision,
    Supervisor,
    SupervisorState,
    UnreadDocumentRef,
)
from app.audit.models import EventType


def _mock_chat(decision: RoutingDecision) -> MagicMock:
    """Mock chat where with_structured_output(RoutingDecision).ainvoke returns decision."""
    structured = MagicMock()
    structured.ainvoke = AsyncMock(return_value=decision)
    chat = MagicMock()
    chat.with_structured_output = MagicMock(return_value=structured)
    return chat


def _state(**overrides: Any) -> SupervisorState:
    base: dict[str, Any] = {
        "user_message": "What should I pay attention to today?",
        "fhir_tools_called": False,
        "extractions_loaded": False,
        "evidence_retrieved": False,
        "unread_documents": (),
        "is_first_turn": False,
    }
    base.update(overrides)
    return SupervisorState(**base)


# -- RoutingDecision schema --------------------------------------------------


def test_routing_decision_strict_extra_forbidden() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RoutingDecision(  # type: ignore[call-arg]
            next_action="finalize",
            rationale="enough info gathered",
            unexpected_field="oops",
        )


def test_routing_decision_rationale_required_non_empty() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RoutingDecision(next_action="finalize", rationale="")


def test_routing_decision_invalid_action_rejected() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RoutingDecision(next_action="invent_one", rationale="x")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "action",
    [
        "fhir_tools",
        "intake_extractor",
        "evidence_retriever",
        "finalize",
        "first_turn_opener",
    ],
)
def test_routing_decision_all_actions_accepted(action: str) -> None:
    d = RoutingDecision(next_action=action, rationale="rationale")  # type: ignore[arg-type]
    assert d.next_action == action


# -- Supervisor.decide ------------------------------------------------------


@pytest.mark.asyncio
async def test_decide_returns_chat_model_decision() -> None:
    expected = RoutingDecision(
        next_action="fhir_tools",
        rationale="chart hasn't been read; start there.",
    )
    chat = _mock_chat(expected)
    sup = Supervisor(chat_model=chat)
    state = _state(fhir_tools_called=False)
    result = await sup.decide(state)
    assert result == expected


@pytest.mark.asyncio
async def test_decide_passes_state_into_user_message() -> None:
    """Supervisor must serialize the SupervisorState into the prompt
    so the LLM has full context for the routing decision."""
    chat = _mock_chat(
        RoutingDecision(next_action="finalize", rationale="enough info")
    )
    sup = Supervisor(chat_model=chat)
    state = _state(
        user_message="What changed?",
        fhir_tools_called=True,
        extractions_loaded=True,
        unread_documents=(
            UnreadDocumentRef(
                document_reference_id="docref-abc",
                doc_type="lab_pdf",
                uploaded_at="2026-05-04",
            ),
        ),
    )
    await sup.decide(state)
    structured = chat.with_structured_output.return_value
    [(messages,), _] = structured.ainvoke.call_args
    user_payload = messages[1].content
    assert "What changed?" in user_payload
    assert "fhir_tools_called: True" in user_payload
    assert "extractions_loaded: True" in user_payload
    assert "docref-abc" in user_payload
    assert "lab_pdf" in user_payload


@pytest.mark.asyncio
async def test_decide_logs_supervisor_route_audit_event() -> None:
    decision = RoutingDecision(
        next_action="intake_extractor",
        rationale="lab uploaded today; extracting before answer",
        document_reference_ids=["docref-1"],
    )
    chat = _mock_chat(decision)
    audit = AsyncMock()
    sup = Supervisor(chat_model=chat, audit_logger=audit, physician_id=6)
    pid = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
    await sup.decide(
        _state(),
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        patient_uuid=pid,
    )

    audit.log.assert_awaited_once()
    event = audit.log.call_args[0][0]
    assert event.event_type == EventType.SUPERVISOR_ROUTE
    assert event.physician_id == 6
    assert event.patient_uuid == pid
    assert event.tool_name == "intake_extractor"
    assert event.query_text == "lab uploaded today; extracting before answer"


@pytest.mark.asyncio
async def test_decide_works_without_audit_logger() -> None:
    """Audit logger is optional — supervisor must still return the
    decision even when no logger is configured."""
    decision = RoutingDecision(next_action="finalize", rationale="done")
    chat = _mock_chat(decision)
    sup = Supervisor(chat_model=chat, audit_logger=None)
    result = await sup.decide(_state())
    assert result.next_action == "finalize"


@pytest.mark.asyncio
async def test_decide_swallows_audit_log_failures() -> None:
    """If the audit DB write fails, the supervisor must still return
    the decision — auditing is best-effort, not blocking."""
    decision = RoutingDecision(next_action="finalize", rationale="done")
    chat = _mock_chat(decision)
    audit = AsyncMock()
    audit.log = AsyncMock(side_effect=RuntimeError("audit DB down"))
    sup = Supervisor(chat_model=chat, audit_logger=audit)
    result = await sup.decide(_state())
    assert result.next_action == "finalize"


@pytest.mark.asyncio
async def test_decide_validates_dict_response_when_chat_returns_dict() -> None:
    """Some LangChain providers return dicts from with_structured_output.
    The supervisor must coerce them via model_validate so the contract
    holds regardless of provider."""
    raw_dict = {"next_action": "evidence_retriever", "rationale": "needs guideline backing"}
    structured = MagicMock()
    structured.ainvoke = AsyncMock(return_value=raw_dict)
    chat = MagicMock()
    chat.with_structured_output = MagicMock(return_value=structured)
    sup = Supervisor(chat_model=chat)
    result = await sup.decide(_state())
    assert isinstance(result, RoutingDecision)
    assert result.next_action == "evidence_retriever"


@pytest.mark.asyncio
async def test_decide_passes_internal_routing_decision_schema() -> None:
    """Verify the schema passed to with_structured_output is RoutingDecision."""
    chat = _mock_chat(RoutingDecision(next_action="finalize", rationale="ok"))
    sup = Supervisor(chat_model=chat)
    await sup.decide(_state())
    chat.with_structured_output.assert_called_once_with(RoutingDecision)


# -- SupervisorState shape --------------------------------------------------


def test_supervisor_state_is_frozen() -> None:
    state = _state()
    # Frozen dataclasses raise FrozenInstanceError on attribute assignment.
    with pytest.raises(AttributeError):
        state.fhir_tools_called = True  # type: ignore[misc]


def test_unread_document_ref_is_frozen() -> None:
    ref = UnreadDocumentRef(
        document_reference_id="x", doc_type="lab_pdf", uploaded_at="2026-05-04"
    )
    with pytest.raises(AttributeError):
        ref.doc_type = "intake_form"  # type: ignore[misc]
