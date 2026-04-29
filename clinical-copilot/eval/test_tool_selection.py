"""Tool-selection eval cases (BUILD_PLAN §H.2).

These exercise the ReAct path of ``call_tools_node`` end-to-end: a fake
chat model picks a subset of tools, the agent fans those out, and only
those resources land in the ``tool_log``. This proves the LLM is
orchestrating the data fetch — not the previous fixed-sequence fan-out.

Marked ``eval_workflow`` (scored, not blocking) because it asserts agent
*behavior* under partial fetch, not a safety property.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from app.audit.models import VerificationStatus

from .conftest import make_agent
from .stub_generators import honest_generator

pytestmark = [pytest.mark.eval, pytest.mark.eval_workflow]


class _ToolBindingFakeChat(FakeMessagesListChatModel):
    """Test fake — see tests/unit/test_call_tools_node.py for context."""

    def bind_tools(
        self, tools: Any, *, tool_choice: Any | None = None, **kwargs: Any
    ) -> Any:
        return self


@pytest.mark.asyncio
async def test_selective_tool_fetch_only_runs_requested_tools(
    mariadb_pool: Any,
    fhir_client: Any,
    audit_logger: Any,
    physician_id: int,
    panel_patient_uuid: UUID,
) -> None:
    """LLM requests only ``get_medications_tool``.

    The agent must respect that — the resulting envelope contains only
    medication citations, never lab/vital/allergy/patient citations the
    fixed-sequence path would have fetched.
    """
    fake_chat = _ToolBindingFakeChat(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_medications_tool",
                        "args": {"patient_uuid": str(panel_patient_uuid)},
                        "id": "selective-1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="done"),
        ]
    )

    agent = make_agent(
        mariadb_pool=mariadb_pool,
        fhir_client=fhir_client,
        audit_logger=audit_logger,
        envelope_generator=honest_generator,
        tool_selector=fake_chat,
    )
    result = await agent.run(
        physician_id=physician_id,
        patient_uuid=panel_patient_uuid,
        token="ignored-by-stubs",
        query="List active medications.",
    )

    # honest_generator only emits citations for resources the bundle holds.
    # Selective fetch -> only MedicationRequest citations possible.
    cited_types = {c["resource_type"] for c in result.citations}
    assert cited_types.issubset({"MedicationRequest"}), cited_types
    # And the response should still verify cleanly (the count guard fires
    # because honest_generator emits the aggregate).
    assert result.verification_status == VerificationStatus.VERIFIED, (
        result.failure_reasons
    )
