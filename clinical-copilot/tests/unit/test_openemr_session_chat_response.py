"""Unit coverage for OpenEMR-session chat responses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from app.main import _openemr_session_chat_response


@dataclass
class _Message:
    content: str


class _FakeSummaryAnswerModel:
    def __init__(self, response: str) -> None:
        self.response = response
        self.messages: list[Any] = []

    async def ainvoke(self, messages: list[Any]) -> _Message:
        self.messages = messages
        return _Message(self.response)


@pytest.mark.asyncio
async def test_openemr_session_chat_response_uses_summary_answer_model() -> None:
    model = _FakeSummaryAnswerModel(
        "The last documented visit was on 2026-04-30 for cough."
    )

    result = await _openemr_session_chat_response(
        "What was the summary of the patient's last visit?",
        {
            "request_id": "req-1",
            "verification_status": "verified",
            "citations": [{"section": "encounters", "resource_type": "Encounter"}],
            "gaps": [],
            "summary": {
                "recent_encounters": [
                    {
                        "period_start": "2026-04-30",
                        "reason": "cough",
                        "status": "finished",
                    }
                ]
            },
        },
        summary_answer_model=model,
    )

    assert result["response"] == "The last documented visit was on 2026-04-30 for cough."
    assert result["citations"] == [{"section": "encounters", "resource_type": "Encounter"}]
    assert "Clinician question: What was the summary" in model.messages[1].content
    assert '"recent_encounters"' in model.messages[1].content


@pytest.mark.asyncio
async def test_openemr_session_chat_response_falls_back_to_narrative_without_model() -> None:
    result = await _openemr_session_chat_response(
        "What medications is the patient on?",
        {"summary": {"narrative": "Maria Garcia is a 58-year-old patient."}},
    )

    assert result["response"] == "Maria Garcia is a 58-year-old patient."
