"""LLM-backed envelope generator + tool-selector chat model for the Agent.

When ``LLM_API_KEY`` is unset, the envelope generator returns a bounded
structured fallback and the tool-selector returns ``None`` (so dev/CI runs
work offline without an LLM). When set, both call the configured chat model
via LangChain ``init_chat_model``.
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
present chart data; the physician interprets.

CLINICAL BOUNDARY (the verification system will BLOCK any response that
violates this — do not attempt workarounds):

  - Present values, dates, drug names, and allergens verbatim from the
    FHIR data. Cite each one.
  - Do NOT diagnose. Do NOT name a condition the patient might have unless
    a Condition resource was actually retrieved and you are citing it.
  - Do NOT recommend treatment, dose changes, medication starts/stops, or
    monitoring strategies.
  - Do NOT flag values as high, low, normal, abnormal, elevated, depressed,
    or critical. Do NOT compare values to reference ranges.
  - Do NOT interpret trends ("worsening", "improving", "trending up",
    "controlled", "uncontrolled"). State the values and dates; the
    physician sees the trend.
  - Do NOT use phrases like "indicates", "suggests", "consistent with",
    "concerning for", "rule out", "differential", "likely", or
    "diagnostic of".
  - If the physician asks an interpretive question ("Is this patient
    diabetic?", "Is this A1C abnormal?", "Should I adjust the dose?"),
    decline politely and present the relevant data instead.

CITATIONS:

  - Every factual claim in your response (every number, date, drug name,
    allergen, condition display) requires a corresponding citation in
    the JSON envelope. Uncited claims will be blocked.
  - When you mention a lab/vital DATE in the response (e.g., the
    ``effectiveDateTime`` like "2026-01-15T10:00:00Z"), include that same
    date string in the citation's ``value`` field. The verifier matches
    response text against citation values; uncited dates will be blocked.
  - Do not invent values, dates, or resource IDs. Use only what is in the
    provided patient data.
  - If data is missing, say so explicitly — do not speculate.

Patient data is provided as JSON below. Read it; cite from it; present
it. Nothing more.
"""


def make_tool_selector_chat_model(
    *,
    llm_model: str,
    api_key: str | None,
) -> Any | None:
    """Return a LangChain ChatModel for tool selection (BUILD_PLAN §H.2).

    Returns ``None`` when ``api_key`` is unset so ``call_tools_node`` falls
    back to the fixed-sequence fan-out for offline / eval mode.
    """
    if not api_key:
        return None
    from langchain.chat_models import init_chat_model

    # gpt-5.2 family enforces temperature=1; LangChain's default of 0.7
    # would 400. Setting it explicitly is safe across providers — gpt-4o
    # and other models accept 1 too.
    return init_chat_model(llm_model, api_key=api_key, temperature=1)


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

    chat_model = init_chat_model(llm_model, api_key=api_key, temperature=1)
    structured = chat_model.with_structured_output(CitationEnvelope)

    async def _live(query: str, bundle: ToolBundle, patient_uuid: UUID) -> CitationEnvelope:
        from langchain_core.messages import HumanMessage, SystemMessage

        context = _format_bundle_for_prompt(bundle, patient_uuid)
        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=f"Patient data:\n{context}\n\nPhysician query: {query}"),
        ]
        result = await structured.ainvoke(messages)
        if isinstance(result, CitationEnvelope):
            return result
        # Provider drift safety net. Try to coerce a dict-shaped response
        # before falling back, since some LangChain provider integrations
        # return a dict that matches the schema instead of the model.
        if isinstance(result, dict):
            try:
                return CitationEnvelope.model_validate(result)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "envelope_generator: dict shape did not coerce to CitationEnvelope; "
                    "falling back. keys=%s",
                    sorted(result.keys()) if hasattr(result, "keys") else "?",
                )
        else:
            logger.warning(
                "envelope_generator: unexpected result type %s; falling back",
                type(result).__name__,
            )
        return build_fallback_envelope(_bundle_to_blocks(bundle))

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
