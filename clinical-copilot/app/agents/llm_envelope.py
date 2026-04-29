"""LLM-backed envelope generator for the Agent.

When ``LLM_API_KEY`` is unset, returns a bounded structured fallback so dev/CI
runs work offline without an LLM. When set, calls the configured chat model
(via LangChain ``init_chat_model``) and parses the structured citation
envelope from the response.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from .envelope import CitationEnvelope
from .fallback_response import build_fallback_envelope

if TYPE_CHECKING:
    from .runner import ToolBundle

EnvelopeGenerator = Callable[[str, "ToolBundle", UUID], Awaitable[CitationEnvelope]]

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are a read-only clinical assistant for a primary care physician. You
present chart data only — no diagnosis, no treatment recommendations, no
clinical interpretation. The physician interprets.

For every factual claim in your response (numbers, dates, drug names,
allergens), emit a corresponding citation in the JSON envelope. The
verification system will block your response if any claim is uncited.

Available patient data is provided as JSON. Do not invent values, dates,
or resource IDs.
"""


def make_llm_envelope_generator(
    *,
    llm_model: str,
    api_key: str | None,
) -> EnvelopeGenerator:
    """Return an EnvelopeGenerator bound to ``llm_model``.

    If ``api_key`` is None or empty, returns a generator that always builds the
    bounded structured fallback — useful for dev/CI without LLM credentials.
    """

    if not api_key:
        logger.info("LLM_API_KEY not set; envelope generator returns structured fallback")

        async def _offline(query: str, bundle: ToolBundle, patient_uuid: UUID) -> CitationEnvelope:
            return build_fallback_envelope(_bundle_to_blocks(bundle))

        return _offline

    # Imported lazily so unit tests don't require langchain provider packages
    # when LLM is offline.
    from langchain.chat_models import init_chat_model

    chat_model = init_chat_model(llm_model, api_key=api_key)
    structured = chat_model.with_structured_output(CitationEnvelope)

    async def _live(query: str, bundle: ToolBundle, patient_uuid: UUID) -> CitationEnvelope:
        from langchain_core.messages import HumanMessage, SystemMessage

        context = _format_bundle_for_prompt(bundle, patient_uuid)
        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=f"Patient data:\n{context}\n\nPhysician query: {query}"),
        ]
        result = await structured.ainvoke(messages)
        if not isinstance(result, CitationEnvelope):  # safety net for provider drift
            return build_fallback_envelope(_bundle_to_blocks(bundle))
        return result

    return _live


def _bundle_to_blocks(bundle: ToolBundle) -> list[dict[str, Any]]:
    return [
        {
            "tool_name": "get_medications",
            "resource_type": "MedicationRequest",
            "items": [dict(m) for m in bundle.medications],
        },
        {
            "tool_name": "get_allergies",
            "resource_type": "AllergyIntolerance",
            "items": [dict(a) for a in bundle.allergies],
        },
        {
            "tool_name": "get_lab_results",
            "resource_type": "Observation",
            "items": [dict(o) for o in bundle.labs],
        },
    ]


def _format_bundle_for_prompt(bundle: ToolBundle, patient_uuid: UUID) -> str:
    import json

    return json.dumps(
        {
            "patient_uuid": str(patient_uuid),
            "patient": dict(bundle.patient) if bundle.patient else None,
            "active_medications": [dict(m) for m in bundle.medications],
            "allergies": [dict(a) for a in bundle.allergies],
            "recent_labs": [dict(o) for o in bundle.labs],
            "vitals": [dict(v) for v in bundle.vitals],
        },
        indent=2,
    )
