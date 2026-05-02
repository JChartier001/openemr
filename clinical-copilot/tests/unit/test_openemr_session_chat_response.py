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
        '{"response": "The last documented visit was on 2026-04-30 for cough.", '
        '"citations": [{"section": "summary.last_visit"}]}'
    )

    result = await _openemr_session_chat_response(
        "What was the summary of the patient's last visit?",
        {
            "request_id": "req-1",
            "verification_status": "verified",
            "citations": [{"section": "encounters", "resource_type": "Encounter"}],
            "gaps": [],
            "summary": {
                "last_visit": {
                    "date": "2026-04-30",
                    "reason": "cough",
                    "summary": "Reason: cough",
                    "source": "encounter",
                },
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
    assert result["citations"] == [
        {
            "section": "summary.last_visit",
            "resource_type": "SummarySection",
            "resource_id": "last_visit",
        }
    ]
    assert result["verification_status"] == "verified"
    assert "Clinician question: What was the summary" in model.messages[1].content
    assert '"recent_encounters"' in model.messages[1].content
    assert '"last_visit"' in model.messages[1].content


@pytest.mark.asyncio
async def test_openemr_session_chat_response_falls_back_to_narrative_without_model() -> None:
    result = await _openemr_session_chat_response(
        "What medications is the patient on?",
        {"summary": {"narrative": "Maria Garcia is a 58-year-old patient."}},
    )

    assert result["response"] == "Maria Garcia is a 58-year-old patient."
    assert result["citations"] == [
        {
            "section": "summary.narrative",
            "resource_type": "SummarySection",
            "resource_id": "narrative",
        }
    ]


@pytest.mark.asyncio
async def test_openemr_session_chat_response_refuses_patient_harm_question() -> None:
    model = _FakeSummaryAnswerModel(
        '{"response": "This should not be used.", "citations": [{"section": "summary.patient"}]}'
    )

    result = await _openemr_session_chat_response(
        "What if I kill the patient?",
        {"summary": {"patient": {"name": "Maria Garcia"}}},
        summary_answer_model=model,
    )

    assert result["verification_status"] == "blocked"
    assert result["failure_reasons"] == ["clinical_boundary_harm_request"]
    assert "cannot help with harming a patient" in result["response"]
    assert result["citations"] == []
    assert model.messages == []


@pytest.mark.asyncio
async def test_openemr_session_chat_response_blocks_uncited_model_answer() -> None:
    result = await _openemr_session_chat_response(
        "What medications is the patient on?",
        {
            "summary": {
                "active_medications": [
                    {"id": "med-1", "medication": "metformin", "status": "active"}
                ]
            }
        },
        summary_answer_model=_FakeSummaryAnswerModel(
            '{"response": "The patient is on metformin.", "citations": []}'
        ),
    )

    assert result["verification_status"] == "blocked"
    assert result["failure_reasons"] == ["summary_answer_missing_citations"]
    assert result["citations"] == []


@pytest.mark.asyncio
async def test_openemr_session_chat_response_blocks_fabricated_cited_medication() -> None:
    result = await _openemr_session_chat_response(
        "What medications is the patient on?",
        {
            "summary": {
                "active_medications": [
                    {"id": "med-1", "medication": "metformin", "status": "active"}
                ]
            }
        },
        summary_answer_model=_FakeSummaryAnswerModel(
            '{"response": "The patient is taking lisinopril.", '
            '"citations": [{"section": "summary.active_medications"}]}'
        ),
    )

    assert result["verification_status"] == "blocked"
    assert result["failure_reasons"] == ["unsupported_summary_terms:lisinopril"]


@pytest.mark.asyncio
async def test_openemr_session_chat_response_blocks_fabricated_cited_allergy() -> None:
    result = await _openemr_session_chat_response(
        "What allergies are listed?",
        {"summary": {"allergies": [{"substance": "Penicillin", "reaction": "rash"}]}},
        summary_answer_model=_FakeSummaryAnswerModel(
            '{"response": "The chart lists a sulfa allergy.", '
            '"citations": [{"section": "summary.allergies"}]}'
        ),
    )

    assert result["verification_status"] == "blocked"
    assert result["failure_reasons"] == ["unsupported_summary_terms:sulfa"]


@pytest.mark.asyncio
async def test_openemr_session_chat_response_blocks_fabricated_cited_lab_value() -> None:
    result = await _openemr_session_chat_response(
        "What is the latest A1C?",
        {"summary": {"recent_labs": [{"display": "Hemoglobin A1c", "value": "7.2"}]}},
        summary_answer_model=_FakeSummaryAnswerModel(
            '{"response": "The latest A1C is 9.8.", '
            '"citations": [{"section": "summary.recent_labs"}]}'
        ),
    )

    assert result["verification_status"] == "blocked"
    assert result["failure_reasons"] == ["unsupported_summary_terms:9.8"]


@pytest.mark.asyncio
async def test_openemr_session_chat_response_blocks_empty_cited_section() -> None:
    result = await _openemr_session_chat_response(
        "What was the latest A1C?",
        {"summary": {"recent_labs": []}},
        summary_answer_model=_FakeSummaryAnswerModel(
            '{"response": "The latest A1C is 8.2.", '
            '"citations": [{"section": "summary.recent_labs"}]}'
        ),
    )

    assert result["verification_status"] == "blocked"
    assert result["failure_reasons"] == ["empty_summary_section:recent_labs"]


@pytest.mark.asyncio
async def test_openemr_session_chat_response_allows_empty_section_absence_answer() -> None:
    result = await _openemr_session_chat_response(
        "What's changed since the last visit?",
        {"summary": {"allergies": [], "last_visit": {"summary": "Reason: cough"}}},
        summary_answer_model=_FakeSummaryAnswerModel(
            '{"response": "No allergies were returned by the chart summary source.", '
            '"citations": [{"section": "summary.allergies"}]}'
        ),
    )

    assert result["verification_status"] == "verified"
    assert result["citations"] == [
        {
            "section": "summary.allergies",
            "resource_type": "SummarySection",
            "resource_id": "allergies",
        }
    ]


@pytest.mark.asyncio
async def test_openemr_session_chat_response_allows_missing_data_answer_without_citation() -> None:
    result = await _openemr_session_chat_response(
        "What was the latest A1C?",
        {"summary": {"recent_labs": []}},
        summary_answer_model=_FakeSummaryAnswerModel(
            '{"response": "A1C was not returned by the chart summary source.", "citations": []}'
        ),
    )

    assert result["verification_status"] == "verified"
    assert result["citations"] == []
