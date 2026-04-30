"""Unit tests for the UC-1 pre-visit summary fast path (Architecture §14).

When the physician's query matches a pre-visit summary intent
(``Summarize this patient``, ``pre-visit summary``, etc.), the agent
skips the LLM call in ``generate_node`` and renders the captured tool
data directly. The result is the same ``CitationEnvelope`` shape as a
verification fallback, just with a different leading header so the
physician sees an affirmative summary instead of a "couldn't verify"
notice.
"""

from __future__ import annotations

import pytest

from app.agents.graph import _is_pre_visit_summary_intent


@pytest.mark.parametrize(
    "query",
    [
        "Summarize this patient.",
        "summarize the patient",
        "Pre-visit summary please.",
        "pre visit summary",
        "Show me a summary.",
        "Show me the pre-visit summary.",
        "give me a summary",
        "tell me about this patient",
        "Tell me about patient.",
        "Patient overview",
        "chart summary",
    ],
)
def test_summary_intent_phrases_match(query: str) -> None:
    assert _is_pre_visit_summary_intent(query), query


@pytest.mark.parametrize(
    "query",
    [
        "What is the latest A1C?",
        "What about her creatinine?",
        "Is she on metformin?",
        "When was her last visit?",
        "Does this patient have allergies?",
        "List active medications.",
    ],
)
def test_conversational_queries_do_not_match(query: str) -> None:
    """UC-2 conversational queries must miss the regex so the LLM path
    handles them — those questions can ask for something more specific
    than a flat data dump."""
    assert not _is_pre_visit_summary_intent(query), query
