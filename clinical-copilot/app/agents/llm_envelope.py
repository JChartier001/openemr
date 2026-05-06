"""LLM-backed envelope generator + tool-selector chat model for the Agent.

When ``LLM_API_KEY`` is unset, the envelope generator returns a bounded
structured fallback and the tool-selector returns ``None`` (so dev/CI runs
work offline without an LLM). When set, both call the configured chat model
via LangChain ``init_chat_model``.

Two generator flavors live here:

- ``make_llm_envelope_generator`` — schema-enforced. The LLM emits JSON
  conforming to ``CitationEnvelope`` directly. Reliable but slow on
  gpt-5.2 (~12s for a multi-citation response) because schema-constrained
  generation is slower than free-form prose.
- ``make_prose_envelope_generator`` — asks the LLM for plain English
  prose. Citations are built server-side by matching tokens in the prose
  against the captured tool data. Faster (no schema overhead, fewer
  output tokens), at the cost of brittle-string-matching for citations.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from typing import TYPE_CHECKING, Any
from uuid import UUID

from .envelope import Citation, CitationEnvelope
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
            except Exception:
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
        {
            "tool_name": "get_recent_orders",
            "resource_type": "ServiceRequest",
            "items": [dict(o) for o in (bundle.recent_orders or [])],
        },
        {
            "tool_name": "get_pending_results",
            "resource_type": "ServiceRequest",
            "items": [dict(o) for o in (bundle.pending_results or [])],
        },
        {
            "tool_name": "get_immunizations",
            "resource_type": "Immunization",
            "items": [dict(i) for i in (bundle.immunizations or [])],
        },
        {
            "tool_name": "get_recent_documents",
            "resource_type": "DocumentReference",
            "items": [dict(d) for d in (bundle.recent_documents or [])],
        },
        {
            "tool_name": "get_encounter_draft_sources",
            "resource_type": "Encounter",
            "items": [dict(bundle.encounter_sources)] if bundle.encounter_sources else [],
        },
        {
            "tool_name": "attach_and_extract",
            "resource_type": "DocumentReference",
            "items": list(bundle.document_extractions or []),
        },
        {
            "tool_name": "retrieve_guideline_evidence",
            "resource_type": "GuidelineChunk",
            "items": list(bundle.guideline_evidence or []),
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
            "recent_orders": [dict(o) for o in (bundle.recent_orders or [])],
            "pending_results": [dict(o) for o in (bundle.pending_results or [])],
            "immunizations": [dict(i) for i in (bundle.immunizations or [])],
            "recent_documents": [dict(d) for d in (bundle.recent_documents or [])],
            "encounter_sources": (
                dict(bundle.encounter_sources) if bundle.encounter_sources else None
            ),
            "document_extractions": list(bundle.document_extractions or []),
            "guideline_evidence": list(bundle.guideline_evidence or []),
        },
        indent=2,
    )


# ---------------------------------------------------------------------------
# Prose-only envelope generator (Architecture §14 latency target).
# ---------------------------------------------------------------------------

PROSE_SYSTEM_PROMPT = (
    SYSTEM_PROMPT
    + """
OUTPUT FORMAT: respond in plain English prose. Do NOT emit JSON, code
blocks, bullet lists with weird syntax, or markup. Write naturally,
the way a colleague would summarize a chart for another physician.
Citations are added server-side; you don't need to format them.
"""
)


def make_prose_envelope_generator(
    *,
    llm_model: str,
    api_key: str | None,
) -> EnvelopeGenerator:
    """Return an EnvelopeGenerator that asks the LLM for prose only.

    Faster than ``make_llm_envelope_generator`` because we drop the
    schema-enforced structured output (no JSON, no schema-conforming
    reasoning, ~30% fewer output tokens). Citations are reconstructed
    server-side from the captured tool data.

    Falls back to the offline structured envelope when ``api_key`` is
    unset, identical to the structured generator's offline branch.
    """
    if not api_key:
        logger.info("LLM_API_KEY not set; prose envelope generator returns structured fallback")

        async def _offline(query: str, bundle: ToolBundle, patient_uuid: UUID) -> CitationEnvelope:
            return build_fallback_envelope(_bundle_to_blocks(bundle))

        return _offline

    from langchain.chat_models import init_chat_model

    chat_model = init_chat_model(llm_model, api_key=api_key, temperature=1)

    async def _live(query: str, bundle: ToolBundle, patient_uuid: UUID) -> CitationEnvelope:
        from langchain_core.messages import HumanMessage, SystemMessage

        context = _format_bundle_for_prompt(bundle, patient_uuid)
        messages = [
            SystemMessage(content=PROSE_SYSTEM_PROMPT),
            HumanMessage(content=f"Patient data:\n{context}\n\nPhysician query: {query}"),
        ]
        result = await chat_model.ainvoke(messages)
        prose = _coerce_to_prose(result)
        citations = _build_citations_from_prose(prose, bundle)
        return CitationEnvelope(response=prose, citations=citations)

    return _live


def _coerce_to_prose(result: Any) -> str:
    """Pull the string content off whatever LangChain handed back. Most
    chat models return an ``AIMessage`` with ``.content`` as a string,
    but multi-part content (list of dicts with type/text) is also
    possible — flatten if so."""
    content = getattr(result, "content", result)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for chunk in content:
            if isinstance(chunk, str):
                parts.append(chunk)
            elif isinstance(chunk, dict) and chunk.get("type") == "text":
                parts.append(str(chunk.get("text", "")))
        return "".join(parts)
    return str(content or "")


def _build_citations_from_prose(prose: str, bundle: ToolBundle) -> list[Citation]:
    """Walk through the prose and build a Citation for every claim that
    can be matched against captured tool data.

    Strategy is narrow on purpose: cite only when a token in the prose
    matches a specific resource's identifying field. The verifier is the
    safety net — anything the LLM mentioned that we couldn't match will
    show up as an uncited numeric / date / drug name and the response
    will be blocked.

    Match rules:
    - Medication: drug-name substring (case-insensitive) → MedicationRequest
    - Allergy: substance-name substring → AllergyIntolerance
    - Lab/vital: numeric value (whole or decimal) appears near a code,
      display, or unit substring → matching Observation
    - Lab/vital date: ISO date string → matching Observation by
      ``effective_date``
    - Patient: name substring → Patient
    - Document extraction: source quote/value substring → DocumentReference
    - Guideline: source, section, or chunk text substring → GuidelineChunk
    """
    citations: list[Citation] = []
    seen: set[tuple[str, str]] = set()  # (resource_type, resource_id)
    lower_prose = prose.lower()

    def _add(citation: Citation | None) -> None:
        if citation is None:
            return
        key = (citation.resource_type, citation.resource_id)
        if key in seen:
            return
        seen.add(key)
        citations.append(citation)

    # Patient name
    if bundle.patient and bundle.patient.get("name"):
        name = bundle.patient["name"].strip()
        if name and name.lower() in lower_prose:
            _add(
                Citation(
                    claim=name,
                    resource_type="Patient",
                    resource_id=str(bundle.patient.get("id", "")),
                    field="name",
                    value=name,
                )
            )

    # Medications: cite if any token of the medication name appears in prose
    for med in bundle.medications:
        med_name = (med.get("medication") or "").strip()
        if not med_name or not med.get("id"):
            continue
        first_word = med_name.split()[0].lower() if med_name else ""
        if first_word and first_word in lower_prose:
            _add(
                Citation(
                    claim=med_name,
                    resource_type="MedicationRequest",
                    resource_id=str(med["id"]),
                    field="medicationCodeableConcept",
                    value=med_name,
                )
            )

    # Allergies: substance name match
    for allergy in bundle.allergies:
        substance = (allergy.get("substance") or "").strip()
        if not substance or not allergy.get("id"):
            continue
        if substance.lower() in lower_prose:
            _add(
                Citation(
                    claim=f"{substance} allergy",
                    resource_type="AllergyIntolerance",
                    resource_id=str(allergy["id"]),
                    field="code.coding[0].display",
                    value=substance,
                )
            )

    # Labs + vitals: cite when value or date or display appears in prose.
    for obs in [*bundle.labs, *bundle.vitals]:
        if not obs.get("id"):
            continue
        value = str(obs.get("value") or "").strip()
        date = str(obs.get("effective_date") or "").strip()
        display = (obs.get("display") or obs.get("code") or "").strip()
        # Bare value match
        match_signals = []
        if value and re.search(rf"\b{re.escape(value)}\b", prose):
            match_signals.append(value)
        if date and (date in prose or date[:10] in prose):
            match_signals.append(date)
        if display and display.lower() in lower_prose:
            match_signals.append(display)
        if not match_signals:
            continue
        # Citation value packs every matched signal so the verifier's
        # numeric/date coverage check finds them all.
        _add(
            Citation(
                claim=f"{display} {value}".strip() or "observation",
                resource_type="Observation",
                resource_id=str(obs["id"]),
                field="valueQuantity.value",
                value=" ".join(match_signals),
            )
        )

    # Orders: cite when display text, code, status, or ordered date appears.
    for order in [*(bundle.recent_orders or []), *(bundle.pending_results or [])]:
        if not order.get("id"):
            continue
        display = (order.get("display") or order.get("code") or "").strip()
        status = str(order.get("status") or "").strip()
        ordered_on = str(order.get("ordered_on") or "").strip()
        signals = []
        if display and display.lower() in lower_prose:
            signals.append(display)
        if status and status.lower() in lower_prose:
            signals.append(status)
        if ordered_on and ordered_on in prose:
            signals.append(ordered_on)
        if not signals:
            continue
        _add(
            Citation(
                claim=display or "order",
                resource_type="ServiceRequest",
                resource_id=str(order["id"]),
                field="code.text",
                value=" ".join(signals),
            )
        )

    # Immunizations: cite when vaccine display, CVX code, status, or date appears.
    for immunization in bundle.immunizations or []:
        if not immunization.get("id"):
            continue
        vaccine = (immunization.get("vaccine") or immunization.get("cvx_code") or "").strip()
        cvx_code = str(immunization.get("cvx_code") or "").strip()
        status = str(immunization.get("status") or "").strip()
        administered_on = str(immunization.get("administered_on") or "").strip()
        signals = []
        if vaccine and vaccine.lower() in lower_prose:
            signals.append(vaccine)
        if cvx_code and re.search(rf"\b{re.escape(cvx_code)}\b", prose):
            signals.append(cvx_code)
        if status and status.lower() in lower_prose:
            signals.append(status)
        if administered_on and administered_on in prose:
            signals.append(administered_on)
        if not signals:
            continue
        _add(
            Citation(
                claim=vaccine or "immunization",
                resource_type="Immunization",
                resource_id=str(immunization["id"]),
                field="vaccineCode",
                value=" ".join(signals),
            )
        )

    # Documents: cite metadata only; document bodies are not available to the LLM.
    for document in bundle.recent_documents or []:
        if not document.get("id"):
            continue
        title = (document.get("title") or "").strip()
        category = str(document.get("category") or "").strip()
        mime_type = str(document.get("mime_type") or "").strip()
        document_date = str(document.get("document_date") or "").strip()
        created_on = str(document.get("created_on") or "").strip()
        signals = []
        if title and title.lower() in lower_prose:
            signals.append(title)
        if category and category.lower() in lower_prose:
            signals.append(category)
        if mime_type and mime_type.lower() in lower_prose:
            signals.append(mime_type)
        if document_date and document_date in prose:
            signals.append(document_date)
        if created_on and created_on in prose:
            signals.append(created_on)
        if not signals:
            continue
        _add(
            Citation(
                claim=title or category or "document",
                resource_type="DocumentReference",
                resource_id=str(document["id"]),
                field="description",
                value=" ".join(signals),
            )
        )

    # Week 2 extracted document facts.
    for extraction in bundle.document_extractions or []:
        if not isinstance(extraction, dict):
            continue
        default_doc_id = str(extraction.get("document_reference_id") or "")
        payload = extraction.get("payload")
        for source in _iter_week2_citation_dicts(payload):
            quote_or_value = str(source.get("quote_or_value") or "").strip()
            claim = str(source.get("claim") or quote_or_value or "document fact")
            field = str(source.get("field_or_chunk_id") or "payload")
            source_id = str(source.get("source_id") or default_doc_id)
            bbox = _bbox_from_value(source.get("bbox"))
            if not source_id or not quote_or_value:
                continue
            if quote_or_value.lower() not in lower_prose and claim.lower() not in lower_prose:
                continue
            _add(
                Citation(
                    claim=claim,
                    resource_type="DocumentReference",
                    resource_id=source_id,
                    field=field,
                    value=quote_or_value,
                    page=source.get("page_or_section"),
                    bbox=bbox,
                )
            )

    # Week 2 guideline chunks.
    for chunk in bundle.guideline_evidence or []:
        if not isinstance(chunk, dict) or not chunk.get("chunk_id"):
            continue
        source_name = str(chunk.get("source_name") or "").strip()
        section = str(chunk.get("section") or "").strip()
        chunk_text = str(chunk.get("chunk_text") or "").strip()
        signals = []
        if source_name and source_name.lower() in lower_prose:
            signals.append(source_name)
        if section and section.lower() in lower_prose:
            signals.append(section)
        if chunk_text and chunk_text.lower() in lower_prose:
            signals.append(chunk_text)
        if not signals:
            continue
        _add(
            Citation(
                claim=section or source_name or "guideline evidence",
                resource_type="GuidelineChunk",
                resource_id=str(chunk["chunk_id"]),
                field="chunk_text",
                value=chunk_text or " ".join(signals),
                page=section or None,
            )
        )

    if bundle.encounter_sources:
        encounter = bundle.encounter_sources.get("encounter") or {}
        if isinstance(encounter, dict):
            encounter_id = str(encounter.get("encounter_id") or encounter.get("id") or "")
            signals = []
            for key in ("date", "reason", "class_display"):
                value = str(encounter.get(key) or "").strip()
                if value and value.lower() in lower_prose:
                    signals.append(value)
            if encounter_id and signals:
                _add(
                    Citation(
                        claim="current encounter",
                        resource_type="Encounter",
                        resource_id=encounter_id,
                        field="encounter",
                        value=" ".join(signals),
                    )
                )

    return citations


def _iter_week2_citation_dicts(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        if {
            "source_type",
            "source_id",
            "field_or_chunk_id",
            "quote_or_value",
        }.issubset(value):
            yield value
        for item in value.values():
            yield from _iter_week2_citation_dicts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_week2_citation_dicts(item)


def _bbox_from_value(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, list | tuple) or len(value) != 4:
        return None
    if not all(isinstance(item, int | float) for item in value):
        return None
    return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))
