"""LangGraph StateGraph for the Clinical Co-Pilot agent (BUILD_PLAN.md §E.3,
§H.2).

Five nodes wired with two conditional edges:

    AUTHORIZE -> CALL_TOOLS -> GENERATE -> VERIFY -> LOG_COMPLETED
        |             |                              ^
        |             +--- iteration_cap_exceeded ---+
        +------- auth_failed --------------------- ---+

Two skip-edges route directly to ``log_completed`` so the audit trail is
always written:

- ``auth_failed`` — physician not authorized for the patient.
- ``tool_iteration_cap_exceeded`` (H.2) — the LLM kept calling tools past
  ``Settings.tool_iteration_cap`` without producing a final answer.

Tool execution has two modes:

- **ReAct mode** (production): when ``deps['tool_selector']`` is set, the
  LLM decides which Phase D tools to invoke via LangChain's tool-calling
  protocol. Iterates until the LLM returns no further tool_calls.
- **Fixed-sequence mode** (offline/eval default): when ``tool_selector`` is
  ``None``, every Phase D tool runs in order (preserves the pre-H.2
  behavior so existing eval cases run without an LLM).

Audit writes are interleaved (BUILD_PLAN §C.4): per-tool events come from
inside each tool, and AUTHORIZE/LOG_COMPLETED frame the request lifecycle.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from time import monotonic
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, StateGraph

from app.audit.models import AuditEvent, EventType, VerificationStatus
from app.auth.authorize import is_authorized_by_uuid
from app.auth.errors import NotAuthorizedError
from app.extraction.normalize import UnsupportedFormatError
from app.extraction.vlm_extractor import ExtractionUnavailableError
from app.guardrails.verify_middleware import verify
from app.observability.braintrust_setup import wrap_node
from app.privacy.phi_scrubber import scrub_phi
from app.rag.retriever import retrieve_guideline_evidence
from app.tools.allergies import get_allergies
from app.tools.attach_and_extract import attach_and_extract
from app.tools.document_selection import select_document_extractions_for_query
from app.tools.documents import DocumentEntry, get_recent_documents
from app.tools.fhir_client import FHIRError
from app.tools.immunizations import get_immunizations
from app.tools.lab_results import get_lab_results
from app.tools.medications import get_medications
from app.tools.patient_summary import get_patient_summary
from app.tools.vitals import get_vitals

from .fallback_response import build_fallback_envelope
from .llm_tools import (
    TOOL_NAME_TO_AUDIT_NAME,
    TOOL_NAME_TO_RESOURCE_TYPE,
    make_tools,
)
from .state import AgentState
from .supervisor import route_request
from .tool_results import CapturedToolResult, ToolGap, ToolResultLog


def _runtime(config: dict[str, Any] | None) -> dict[str, Any]:
    """Pull the per-request runtime context out of LangGraph's ``config``.

    Infrastructure deps (``pool``, ``fhir_client``, ``audit_logger``,
    ``envelope_generator``, ``tool_selector``, ``openemr_tz``,
    ``tool_iteration_cap``) and the per-request OAuth ``token`` live here,
    not in ``state`` — they aren't serializable and they shouldn't roll
    forward across turn checkpoints.
    """
    if config is None:
        raise RuntimeError("agent runtime config missing — Agent.run must pass config")
    configurable = config.get("configurable") or {}
    runtime: dict[str, Any] | None = configurable.get("runtime")
    if runtime is None:
        raise RuntimeError("agent runtime config missing 'runtime' key — Agent.run wiring broken")
    return runtime


def _gap_from_exception(tool_name: str, exc: Exception) -> ToolGap:
    """Build a ToolGap from a tool exception, sanitizing the reason for
    physician-safe display (no stack traces, no raw exception strings with
    file paths or SQL fragments)."""
    if isinstance(exc, NotAuthorizedError):
        reason = "not_authorized"
    elif isinstance(exc, FHIRError):
        # FHIRError messages are already short-form ("FHIR HTTP 503", "FHIR
        # request exhausted retries") — safe for surfacing.
        reason = str(exc) or "FHIR error"
    else:
        reason = type(exc).__name__
    return ToolGap(tool_name=tool_name, reason=reason, exception_class=type(exc).__name__)


logger = logging.getLogger(__name__)

_TOOL_SELECTION_SYSTEM_PROMPT = """\
You are a tool-selection agent for a read-only clinical co-pilot. You do
not generate the final response — you only decide which patient-data tools
to call.

The active patient's FHIR UUID is: {patient_uuid}
Supervisor route for this turn: {supervisor_route}

Available tools:
- get_patient_summary_tool: demographic summary
- get_lab_results_tool: recent lab Observations
- get_vitals_tool: recent vital-sign Observations
- get_medications_tool: active medications
- get_recent_orders_tool: recent lab/procedure/imaging orders
- get_pending_results_tool: orders without final resulted data
- get_immunizations_tool: vaccine and immunization history
- get_recent_documents_tool: recent document metadata, outside records, scanned reports
- attach_and_extract_tool: extract facts from an uploaded OpenEMR DocumentReference
- retrieve_guideline_evidence_tool: retrieve guideline evidence chunks
- get_encounter_draft_sources_tool: current encounter sources for Draft A/P and Close Check
- get_allergies_tool: allergies and intolerances

Call the tools that are relevant to the physician's question. Call only
the tools you need; do not fan out unnecessarily. When you have all the
data required to answer, return without further tool calls — a separate
synthesis step will compose the cited response.

Always pass ``patient_uuid={patient_uuid}`` (the active patient). Do not
invent or substitute a different UUID.
"""


@wrap_node("authorize")
async def authorize_node(state: AgentState, config: dict[str, Any]) -> dict[str, Any]:
    runtime = _runtime(config)
    await runtime["audit_logger"].log(
        AuditEvent(
            request_id=state["request_id"],
            event_type=EventType.REQUEST_STARTED,
            physician_id=state["physician_id"],
            patient_uuid=state["patient_uuid"],
            query_text=state["query"],
        )
    )
    allowed = await is_authorized_by_uuid(
        state["physician_id"],
        state["patient_uuid"],
        pool=runtime["pool"],
        openemr_tz=runtime["openemr_tz"],
    )
    return {"auth_failed": not allowed}


@wrap_node("call_tools")
async def call_tools_node(state: AgentState, config: dict[str, Any]) -> dict[str, Any]:
    runtime = _runtime(config)
    # UC-1 fast path: a pre-visit summary needs every tool. Don't pay the
    # ReAct loop's two LLM round-trips (one to pick tools, one to confirm
    # done) when we already know the answer is "all of them."
    if runtime.get("tool_selector") is None or _is_pre_visit_summary_intent(state["query"]):
        return await _call_tools_fixed_sequence(state, runtime)
    return await _call_tools_react(state, runtime)


@wrap_node("supervisor")
async def supervisor_node(state: AgentState, config: dict[str, Any]) -> dict[str, Any]:
    runtime = _runtime(config)
    decision = route_request(state["query"])
    await runtime["audit_logger"].log(
        AuditEvent(
            request_id=state["request_id"],
            event_type=EventType.SUPERVISOR_ROUTE,
            physician_id=state["physician_id"],
            patient_uuid=state["patient_uuid"],
            tool_name="supervisor",
            fhir_resource_type="AgentRoute",
            fhir_resource_ids=decision.workers,
            resource_count=len(decision.workers),
            failure_reason=",".join(decision.reason_codes) or None,
        )
    )
    return {"supervisor_route": decision.to_dict()}


async def _call_tools_fixed_sequence(state: AgentState, runtime: dict[str, Any]) -> dict[str, Any]:
    """Pre-H.2 fan-out: call every Phase D tool unconditionally.

    Runs when no LLM tool-selector is configured. Preserves the offline /
    test-default behavior so existing eval cases work without an LLM.

    Each tool call is wrapped in a try/except (BUILD_PLAN §H.3) — a
    ``FHIRError`` or ``NotAuthorizedError`` becomes a ``ToolGap`` and the
    pipeline continues with whatever data the other tools returned.
    """
    kwargs: dict[str, Any] = {
        "physician_id": state["physician_id"],
        "patient_uuid": state["patient_uuid"],
        "pool": runtime["pool"],
        "fhir_client": runtime["fhir_client"],
        "token": runtime["token"],
        "audit_logger": runtime["audit_logger"],
        "request_id": state["request_id"],
        "openemr_tz": runtime["openemr_tz"],
    }

    log = ToolResultLog(active_patient_uuid=state["patient_uuid"])
    gaps: list[ToolGap] = []

    async def _safe(
        coro_factory: Callable[[], Awaitable[Any]],
        tool_name: str,
        default: Any,
    ) -> Any:
        try:
            return await coro_factory()
        except (FHIRError, NotAuthorizedError) as exc:
            gaps.append(_gap_from_exception(tool_name, exc))
            return default

    patient = await _safe(lambda: get_patient_summary(**kwargs), "get_patient_summary", None)
    labs = await _safe(lambda: get_lab_results(**kwargs), "get_lab_results", [])
    vitals = await _safe(lambda: get_vitals(**kwargs), "get_vitals", [])
    medications = await _safe(lambda: get_medications(**kwargs), "get_medications", [])
    immunizations = await _safe(lambda: get_immunizations(**kwargs), "get_immunizations", [])
    recent_documents = await _safe(
        lambda: get_recent_documents(**kwargs), "get_recent_documents", []
    )
    allergies = await _safe(lambda: get_allergies(**kwargs), "get_allergies", [])

    # Imported here to avoid the circular import that would arise if state.py
    # ran the runtime import.
    from .runner import ToolBundle

    bundle = ToolBundle(
        patient=patient,
        labs=labs,
        vitals=vitals,
        medications=medications,
        allergies=allergies,
        immunizations=immunizations,
        recent_documents=recent_documents,
    )

    failed_tools = {g.tool_name for g in gaps}
    if "get_patient_summary" not in failed_tools:
        log.record(
            CapturedToolResult(
                tool_name="get_patient_summary",
                patient_uuid=state["patient_uuid"],
                fhir_resource_type="Patient",
                fhir_resource_ids=(patient["id"],) if patient else (),
            )
        )
        if patient and patient.get("birth_date"):
            log.add_data_strings([patient["birth_date"]])
    if "get_lab_results" not in failed_tools:
        log.record(
            CapturedToolResult(
                tool_name="get_lab_results",
                patient_uuid=state["patient_uuid"],
                fhir_resource_type="Observation",
                fhir_resource_ids=tuple(o["id"] for o in labs if o["id"]),
            )
        )
        log.add_data_strings([o.get("effective_date") or "" for o in labs])
    if "get_vitals" not in failed_tools:
        log.record(
            CapturedToolResult(
                tool_name="get_vitals",
                patient_uuid=state["patient_uuid"],
                fhir_resource_type="Observation",
                fhir_resource_ids=tuple(o["id"] for o in vitals if o["id"]),
            )
        )
        log.add_data_strings([o.get("effective_date") or "" for o in vitals])
    if "get_medications" not in failed_tools:
        log.record(
            CapturedToolResult(
                tool_name="get_medications",
                patient_uuid=state["patient_uuid"],
                fhir_resource_type="MedicationRequest",
                fhir_resource_ids=tuple(m["id"] for m in medications if m["id"]),
            )
        )
        log.add_data_strings([m.get("authored_on") or "" for m in medications])
    if "get_immunizations" not in failed_tools:
        log.record(
            CapturedToolResult(
                tool_name="get_immunizations",
                patient_uuid=state["patient_uuid"],
                fhir_resource_type="Immunization",
                fhir_resource_ids=tuple(i["id"] for i in immunizations if i["id"]),
            )
        )
        log.add_data_strings([i.get("administered_on") or "" for i in immunizations])
    if "get_recent_documents" not in failed_tools:
        log.record(
            CapturedToolResult(
                tool_name="get_recent_documents",
                patient_uuid=state["patient_uuid"],
                fhir_resource_type="DocumentReference",
                fhir_resource_ids=tuple(d["id"] for d in recent_documents if d["id"]),
            )
        )
        log.add_data_strings(
            [d.get("document_date") or d.get("created_on") or "" for d in recent_documents]
        )
    if "get_allergies" not in failed_tools:
        log.record(
            CapturedToolResult(
                tool_name="get_allergies",
                patient_uuid=state["patient_uuid"],
                fhir_resource_type="AllergyIntolerance",
                fhir_resource_ids=tuple(a["id"] for a in allergies if a["id"]),
            )
        )

    document_extractions, guideline_evidence = await _call_supervisor_workers_fixed(
        state=state,
        runtime=runtime,
        log=log,
        gaps=gaps,
        recent_documents=recent_documents,
    )
    bundle.document_extractions = document_extractions
    bundle.guideline_evidence = guideline_evidence

    return {"bundle": bundle, "tool_log": log, "tool_iterations_used": 1, "gaps": gaps}


async def _call_supervisor_workers_fixed(
    *,
    state: AgentState,
    runtime: dict[str, Any],
    log: ToolResultLog,
    gaps: list[ToolGap],
    recent_documents: list[DocumentEntry] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run Week 2 workers from the deterministic supervisor route.

    This path matters for offline/eval mode where no LLM tool selector is
    configured. Production ReAct mode still sees the same route in its tool
    selection prompt, but the deterministic path gives the supervisor an
    inspectable implementation even without model calls.
    """
    route = state.get("supervisor_route") or {}
    workers = set(route.get("workers") or [])
    document_extractions: list[dict[str, Any]] = []
    guideline_evidence: list[dict[str, Any]] = []

    route_doc_type = route.get("doc_type")
    doc_type_value = route_doc_type if route_doc_type in {"lab_pdf", "intake_form"} else None
    selected_documents = select_document_extractions_for_query(
        query=state["query"],
        documents=recent_documents or [],
        route_doc_type=doc_type_value,
    )

    if "intake-extractor" in workers or selected_documents:
        extraction_requests: list[tuple[str | None, str | None]] = []
        if selected_documents:
            extraction_requests = [
                (selection.document["id"], selection.doc_type) for selection in selected_documents
            ]
        else:
            route_document_reference_id = route.get("document_reference_id")
            extraction_requests = [
                (
                    route_document_reference_id
                    if isinstance(route_document_reference_id, str)
                    else None,
                    doc_type_value,
                )
            ]
        extraction_pool = runtime.get("extraction_pool")
        for document_reference_id, doc_type in extraction_requests:
            if not isinstance(document_reference_id, str):
                if doc_type in {"lab_pdf", "intake_form"}:
                    gaps.append(
                        ToolGap(
                            tool_name="attach_and_extract",
                            reason="document_reference_id_missing",
                            exception_class="ValueError",
                        )
                    )
                continue
            if doc_type not in {"lab_pdf", "intake_form"}:
                gaps.append(
                    ToolGap(
                        tool_name="attach_and_extract",
                        reason="doc_type_missing",
                        exception_class="ValueError",
                    )
                )
                continue
            if extraction_pool is None:
                gaps.append(
                    ToolGap(
                        tool_name="attach_and_extract",
                        reason="extraction_pool_unavailable",
                        exception_class="RuntimeError",
                    )
                )
                continue
            try:
                extraction = await attach_and_extract(
                    physician_id=state["physician_id"],
                    patient_uuid=state["patient_uuid"],
                    document_reference_id=document_reference_id,
                    doc_type=doc_type,
                    pool=runtime["pool"],
                    extraction_pool=extraction_pool,
                    fhir_client=runtime["fhir_client"],
                    token=runtime["token"],
                    audit_logger=runtime["audit_logger"],
                    request_id=state["request_id"],
                    openemr_tz=runtime["openemr_tz"],
                    configured_strategy_version=runtime.get(
                        "extraction_strategy_version", "w2_mvp_v1"
                    ),
                    vlm_model=runtime.get("vlm_model"),
                    extractor=runtime.get("document_extractor"),
                    openemr_session_document_url=runtime.get("openemr_session_document_url"),
                    openemr_session_document_secret=runtime.get(
                        "openemr_session_document_secret"
                    ),
                    http_client=runtime.get("http_client"),
                )
                document_extractions.append(extraction)
                log.record(
                    CapturedToolResult(
                        tool_name="attach_and_extract",
                        patient_uuid=state["patient_uuid"],
                        fhir_resource_type="DocumentReference",
                        fhir_resource_ids=(document_reference_id,),
                    )
                )
            except (
                ExtractionUnavailableError,
                FHIRError,
                NotAuthorizedError,
                PermissionError,
                UnsupportedFormatError,
            ) as exc:
                gaps.append(_gap_from_exception("attach_and_extract", exc))

    if "evidence-retriever" in workers:
        try:
            extraction_pool = runtime.get("extraction_pool")
            if extraction_pool is None:
                guideline_evidence = await retrieve_guideline_evidence(
                    query=state["query"],
                    corpus_path=runtime.get("guideline_corpus_path", "rag/corpus/guidelines.jsonl"),
                    audit_logger=runtime["audit_logger"],
                    request_id=state["request_id"],
                    physician_id=state["physician_id"],
                    patient_uuid=state["patient_uuid"],
                )
            else:
                async with extraction_pool.acquire() as conn:
                    guideline_evidence = await retrieve_guideline_evidence(
                        query=state["query"],
                        corpus_path=runtime.get(
                            "guideline_corpus_path", "rag/corpus/guidelines.jsonl"
                        ),
                        conn=conn,
                        audit_logger=runtime["audit_logger"],
                        request_id=state["request_id"],
                        physician_id=state["physician_id"],
                        patient_uuid=state["patient_uuid"],
                    )
            log.record(
                CapturedToolResult(
                    tool_name="retrieve_guideline_evidence",
                    patient_uuid=state["patient_uuid"],
                    fhir_resource_type="GuidelineChunk",
                    fhir_resource_ids=tuple(
                        str(chunk.get("chunk_id"))
                        for chunk in guideline_evidence
                        if chunk.get("chunk_id")
                    ),
                )
            )
        except Exception as exc:
            gaps.append(_gap_from_exception("retrieve_guideline_evidence", exc))

    return document_extractions, guideline_evidence


async def _call_tools_react(state: AgentState, runtime: dict[str, Any]) -> dict[str, Any]:
    """ReAct loop — the LLM decides which tools to invoke (BUILD_PLAN §H.2).

    Returns ``tool_iteration_cap_exceeded=True`` if the LLM keeps emitting
    tool_calls past the cap; the routing edge will skip generation and go
    straight to log_completed.
    """
    iteration_cap: int = int(runtime.get("tool_iteration_cap", 6))

    prior_bundle = state.get("bundle")

    tools = make_tools(
        physician_id=state["physician_id"],
        pool=runtime["pool"],
        fhir_client=runtime["fhir_client"],
        token=runtime["token"],
        audit_logger=runtime["audit_logger"],
        request_id=state["request_id"],
        openemr_tz=runtime["openemr_tz"],
        encounter_id=state.get("encounter_id"),
        source_bundle=prior_bundle,
        extraction_pool=runtime.get("extraction_pool"),
        configured_strategy_version=runtime.get("extraction_strategy_version", "w2_mvp_v1"),
        vlm_model=runtime.get("vlm_model"),
        extractor=runtime.get("document_extractor"),
        guideline_corpus_path=runtime.get("guideline_corpus_path", "rag/corpus/guidelines.jsonl"),
        openemr_session_document_url=runtime.get("openemr_session_document_url"),
        openemr_session_document_secret=runtime.get("openemr_session_document_secret"),
        http_client=runtime.get("http_client"),
    )
    tools_by_name = {t.name: t for t in tools}
    chat_model = runtime["tool_selector"].bind_tools(tools)

    # Preserve any prior-turn bundle / tool_log carried by the checkpointer
    # (BUILD_PLAN §H.4). If the LLM decides "no more tools needed" because
    # turn 1 already fetched everything, turn 2 must keep that data — not
    # rebuild an empty bundle and lie to the user about what's on file.
    captured: dict[str, Any] = {
        "patient": getattr(prior_bundle, "patient", None) if prior_bundle else None,
        "labs": list(getattr(prior_bundle, "labs", []) or []) if prior_bundle else [],
        "vitals": list(getattr(prior_bundle, "vitals", []) or []) if prior_bundle else [],
        "medications": (
            list(getattr(prior_bundle, "medications", []) or []) if prior_bundle else []
        ),
        "allergies": list(getattr(prior_bundle, "allergies", []) or []) if prior_bundle else [],
        "recent_orders": (
            list(getattr(prior_bundle, "recent_orders", []) or []) if prior_bundle else []
        ),
        "pending_results": (
            list(getattr(prior_bundle, "pending_results", []) or []) if prior_bundle else []
        ),
        "immunizations": (
            list(getattr(prior_bundle, "immunizations", []) or []) if prior_bundle else []
        ),
        "recent_documents": (
            list(getattr(prior_bundle, "recent_documents", []) or []) if prior_bundle else []
        ),
        "encounter_sources": (
            getattr(prior_bundle, "encounter_sources", None) if prior_bundle else None
        ),
        "document_extractions": (
            list(getattr(prior_bundle, "document_extractions", []) or []) if prior_bundle else []
        ),
        "guideline_evidence": (
            list(getattr(prior_bundle, "guideline_evidence", []) or []) if prior_bundle else []
        ),
    }
    log = state.get("tool_log") or ToolResultLog(active_patient_uuid=state["patient_uuid"])
    gaps: list[ToolGap] = []
    # Tools actually invoked this turn. The completeness check on the
    # cumulative tool_log would otherwise fire on every follow-up: turn
    # 1 fetches meds, turn 2 asks an unrelated question, the verifier
    # demands the turn-2 prose cite all turn-1 meds — which a focused
    # follow-up never does.
    this_turn_tools: set[str] = set()

    messages: list[Any] = [
        SystemMessage(
            content=_TOOL_SELECTION_SYSTEM_PROMPT.format(
                patient_uuid=str(state["patient_uuid"]),
                supervisor_route=json.dumps(state.get("supervisor_route") or {}),
            )
        ),
        HumanMessage(content=state["query"]),
    ]

    iterations = 0
    cap_exceeded = False
    while True:
        if iterations >= iteration_cap:
            cap_exceeded = True
            break
        iterations += 1

        try:
            ai_message = await chat_model.ainvoke(messages)
        except Exception as exc:
            # Tool-selection LLM failed (rate limit, network, etc.). Stop
            # iterating and proceed with whatever bundle accumulated so far.
            # BUILD_PLAN §H.3 lists "LLM-rate-limited" as a graceful case.
            logger.warning("tool_selector LLM call failed at iter=%d: %s", iterations, exc)
            gaps.append(
                ToolGap(
                    tool_name="tool_selector",
                    reason="LLM unavailable",
                    exception_class=type(exc).__name__,
                )
            )
            break
        if not isinstance(ai_message, AIMessage):  # safety net for provider drift
            logger.warning("tool_selector returned non-AIMessage: %s", type(ai_message))
            break
        messages.append(ai_message)
        tool_calls = getattr(ai_message, "tool_calls", None) or []
        if not tool_calls:
            break

        for call in tool_calls:
            tool_name = call["name"]
            args = call.get("args") or {}
            target = tools_by_name.get(tool_name)
            if target is None:
                logger.warning("LLM requested unknown tool: %s", tool_name)
                messages.append(
                    ToolMessage(
                        content=f"unknown tool: {tool_name}",
                        tool_call_id=call.get("id", ""),
                    )
                )
                continue

            audit_name = TOOL_NAME_TO_AUDIT_NAME.get(tool_name, tool_name)
            this_turn_tools.add(audit_name)
            try:
                result = await target.ainvoke(args)
            except (FHIRError, NotAuthorizedError) as exc:
                gaps.append(_gap_from_exception(audit_name, exc))
                messages.append(
                    ToolMessage(
                        content=f"error: {audit_name} unavailable",
                        tool_call_id=call.get("id", ""),
                    )
                )
                continue
            _record_tool_result(state, log, captured, tool_name, result)
            messages.append(
                ToolMessage(
                    content=json.dumps(result, default=str),
                    tool_call_id=call.get("id", ""),
                )
            )

    from .runner import ToolBundle

    bundle = ToolBundle(
        patient=captured["patient"],
        labs=captured["labs"],
        vitals=captured["vitals"],
        medications=captured["medications"],
        allergies=captured["allergies"],
        immunizations=captured["immunizations"],
        recent_documents=captured["recent_documents"],
        encounter_sources=captured["encounter_sources"],
        recent_orders=captured["recent_orders"],
        pending_results=captured["pending_results"],
        document_extractions=captured["document_extractions"],
        guideline_evidence=captured["guideline_evidence"],
    )
    return {
        "bundle": bundle,
        "tool_log": log,
        "tool_iterations_used": iterations,
        "tool_iteration_cap_exceeded": cap_exceeded,
        "gaps": gaps,
        "current_turn_tools": frozenset(this_turn_tools),
    }


def _record_tool_result(
    state: AgentState,
    log: ToolResultLog,
    captured: dict[str, Any],
    tool_name: str,
    result: Any,
) -> None:
    """Mirror the result into both the typed ToolBundle slots and the
    verification log, keyed on the LangChain tool name."""
    audit_name = TOOL_NAME_TO_AUDIT_NAME.get(tool_name, tool_name)
    resource_type = TOOL_NAME_TO_RESOURCE_TYPE.get(tool_name, "Unknown")
    ids: tuple[str, ...]

    if tool_name == "get_patient_summary_tool":
        captured["patient"] = result
        ids = (result["id"],) if result and result.get("id") else ()
        if result and result.get("birth_date"):
            log.add_data_strings([result["birth_date"]])
    elif tool_name == "get_lab_results_tool":
        captured["labs"] = list(result or [])
        ids = tuple(o["id"] for o in (result or []) if o.get("id"))
        log.add_data_strings([o.get("effective_date") or "" for o in (result or [])])
    elif tool_name == "get_vitals_tool":
        captured["vitals"] = list(result or [])
        ids = tuple(o["id"] for o in (result or []) if o.get("id"))
        log.add_data_strings([o.get("effective_date") or "" for o in (result or [])])
    elif tool_name == "get_medications_tool":
        captured["medications"] = list(result or [])
        ids = tuple(m["id"] for m in (result or []) if m.get("id"))
        log.add_data_strings([m.get("authored_on") or "" for m in (result or [])])
    elif tool_name == "get_allergies_tool":
        captured["allergies"] = list(result or [])
        ids = tuple(a["id"] for a in (result or []) if a.get("id"))
    elif tool_name == "get_recent_orders_tool":
        captured["recent_orders"] = list(result or [])
        ids = tuple(o["id"] for o in (result or []) if o.get("id"))
        log.add_data_strings([o.get("ordered_on") or "" for o in (result or [])])
    elif tool_name == "get_pending_results_tool":
        captured["pending_results"] = list(result or [])
        ids = tuple(o["id"] for o in (result or []) if o.get("id"))
        log.add_data_strings([o.get("ordered_on") or "" for o in (result or [])])
    elif tool_name == "get_immunizations_tool":
        captured["immunizations"] = list(result or [])
        ids = tuple(i["id"] for i in (result or []) if i.get("id"))
        log.add_data_strings([i.get("administered_on") or "" for i in (result or [])])
    elif tool_name == "get_recent_documents_tool":
        captured["recent_documents"] = list(result or [])
        ids = tuple(d["id"] for d in (result or []) if d.get("id"))
        log.add_data_strings(
            [d.get("document_date") or d.get("created_on") or "" for d in (result or [])]
        )
    elif tool_name == "get_encounter_draft_sources_tool":
        captured["encounter_sources"] = result
        encounter = result.get("encounter") if isinstance(result, dict) else None
        ids = (str(encounter.get("encounter_id")),) if isinstance(encounter, dict) else ()
        dates: list[str] = []
        if isinstance(encounter, dict) and encounter.get("date"):
            dates.append(str(encounter["date"]))
        if isinstance(result, dict):
            for collection in ("soap_notes", "clinical_notes", "vitals", "orders"):
                for item in result.get(collection) or []:
                    if isinstance(item, dict):
                        date_value = item.get("date") or item.get("ordered_on")
                        if date_value:
                            dates.append(str(date_value))
        log.add_data_strings(dates)
    elif tool_name == "get_source_section_tool":
        ids = (
            (str(result.get("section")),)
            if isinstance(result, dict) and result.get("found")
            else ()
        )
    elif tool_name == "attach_and_extract_tool":
        ids = (
            (str(result.get("document_reference_id")),)
            if isinstance(result, dict) and result.get("document_reference_id")
            else ()
        )
        if isinstance(result, dict):
            captured.setdefault("document_extractions", []).append(result)
    elif tool_name == "retrieve_guideline_evidence_tool":
        ids = tuple(
            str(item.get("chunk_id"))
            for item in (result or [])
            if isinstance(item, dict) and item.get("chunk_id")
        )
        if isinstance(result, list):
            captured.setdefault("guideline_evidence", []).extend(result)
    else:
        ids = ()

    log.record(
        CapturedToolResult(
            tool_name=audit_name,
            patient_uuid=state["patient_uuid"],
            fhir_resource_type=resource_type,
            fhir_resource_ids=ids,
        )
    )


@wrap_node("generate")
async def generate_node(state: AgentState, config: dict[str, Any]) -> dict[str, Any]:
    runtime = _runtime(config)
    # UC-1 (summary intent) still skips the ReAct tool-selection LLM via
    # the call_tools fast path. Generation, however, goes through the
    # prose generator so the physician gets real summary prose
    # ("Maria Garcia, 57F, on metformin/lisinopril/atorvastatin...") not
    # a bulleted data dump. With tool-selection skipped the total UC-1
    # latency is one LLM call (~3-4s) — inside the 3-5s architecture
    # budget.
    envelope = await runtime["envelope_generator"](
        state["query"], state["bundle"], state["patient_uuid"]
    )
    # Surface the raw LLM prose on the active Braintrust span so
    # developers can inspect what the model actually said, including the
    # text that gets dropped when the verifier rejects it. Audit DB and
    # the user-facing API never see this prose unless it's verified.
    _log_to_current_span(
        {
            "draft_response": envelope.response,
            "draft_citations_count": len(envelope.citations),
        }
    )
    return {"raw_envelope": envelope}


@wrap_node("verify")
async def verify_node(state: AgentState, config: dict[str, Any]) -> dict[str, Any]:
    gaps: list[ToolGap] = state.get("gaps") or []
    gap_notes = tuple(g.as_note() for g in gaps)
    raw_envelope = state["raw_envelope"]
    result = verify(
        raw_envelope,
        state["tool_log"],
        gap_notes=gap_notes,
        current_turn_tools=state.get("current_turn_tools"),
    )
    if result.status == VerificationStatus.VERIFIED:
        _log_to_current_span(
            {
                "verdict": "verified",
                "draft_response": raw_envelope.response,
                "final_response": raw_envelope.response,
                "failures": [],
            }
        )
        return {
            "final_envelope": raw_envelope,
            "verification_status": result.status,
            "failure_reasons": result.failures,
        }
    fallback = build_fallback_envelope(_bundle_for_fallback(state["bundle"]), gap_notes=gap_notes)
    verdict = result.status.value if hasattr(result.status, "value") else str(result.status)
    _log_to_current_span(
        {
            "verdict": verdict,
            "draft_response": raw_envelope.response,
            "final_response": fallback.response,
            "failures": list(result.failures),
        }
    )
    return {
        "final_envelope": fallback,
        "verification_status": result.status,
        "failure_reasons": result.failures,
    }


def _log_to_current_span(fields: dict[str, Any]) -> None:
    """Append metadata to the currently-active Braintrust span, if any.

    No-op when Braintrust isn't installed or no logger has been
    initialized — keeps tests and key-less dev runs working unchanged.
    """
    try:
        import braintrust
    except ImportError:
        return
    try:
        span = braintrust.current_span()
    except Exception:
        return
    if span is None:
        return
    with suppress(Exception):
        span.log(metadata=scrub_phi(fields))


@wrap_node("log_completed")
async def log_completed_node(state: AgentState, config: dict[str, Any]) -> dict[str, Any]:
    runtime = _runtime(config)
    latency_ms = int((monotonic() - state["start_monotonic"]) * 1000)

    if state.get("auth_failed"):
        await runtime["audit_logger"].log(
            AuditEvent(
                request_id=state["request_id"],
                event_type=EventType.REQUEST_FAILED,
                physician_id=state["physician_id"],
                patient_uuid=state["patient_uuid"],
                failure_reason="not_authorized",
                latency_ms=latency_ms,
            )
        )
        return {}

    if state.get("tool_iteration_cap_exceeded"):
        await runtime["audit_logger"].log(
            AuditEvent(
                request_id=state["request_id"],
                event_type=EventType.REQUEST_FAILED,
                physician_id=state["physician_id"],
                patient_uuid=state["patient_uuid"],
                failure_reason="tool_iteration_cap",
                latency_ms=latency_ms,
            )
        )
        return {}

    final = state["final_envelope"]
    verification_status = state["verification_status"]
    failure_reasons = state.get("failure_reasons", ())
    await runtime["audit_logger"].log(
        AuditEvent(
            request_id=state["request_id"],
            event_type=EventType.REQUEST_COMPLETED,
            physician_id=state["physician_id"],
            patient_uuid=state["patient_uuid"],
            response_text=final.response,
            verification_status=verification_status,
            latency_ms=latency_ms,
            failure_reason=" | ".join(failure_reasons) or None,
        )
    )
    return {}


def _route_after_authorize(state: AgentState) -> str:
    return "log_completed" if state.get("auth_failed") else "supervisor"


def _route_after_call_tools(state: AgentState) -> str:
    return "log_completed" if state.get("tool_iteration_cap_exceeded") else "generate"


def _bundle_for_fallback(bundle: Any) -> list[dict[str, Any]]:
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
            "tool_name": "get_vitals",
            "resource_type": "Observation",
            "items": [dict(v) for v in bundle.vitals],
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


# UC-1 fast path (Architecture §14): a pre-visit summary asks the agent to
# present source data, not interpret it. The LLM call in ``generate_node``
# is the single biggest contributor to per-request latency (~12s on
# gpt-5.2-chat-latest for a multi-tool bundle); skipping it for this
# intent puts UC-1 inside the 3-5s budget.
#
# Intent detection is intentionally simple: explicit phrases the physician
# or front-end uses to ask for a summary. UC-2 conversational queries
# ("what's her last A1C?") miss this regex and stay on the LLM path.
_SUMMARY_INTENT_RE = re.compile(
    r"\b(?:"
    r"summari[sz]e\b"
    r"|pre[\s-]?visit\s+summary"
    r"|(?:show|give)\s+me\s+(?:a\s+)?(?:pre[\s-]?visit\s+)?summary"
    r"|tell\s+me\s+about\s+(?:this\s+)?patient"
    r"|patient\s+overview"
    r"|chart\s+summary"
    r")\b",
    re.IGNORECASE,
)


def _is_pre_visit_summary_intent(query: str) -> bool:
    """Whether the physician's query is a pre-visit summary request."""
    return _SUMMARY_INTENT_RE.search(query) is not None


def build_compiled_graph(checkpointer: Any | None = None) -> Any:
    """Compile the StateGraph once. Reuse the result across all requests.

    ``checkpointer`` (BUILD_PLAN §H.4) is an optional LangGraph checkpointer
    (``AsyncSqliteSaver`` in production, ``MemorySaver`` in tests). When set,
    ``Agent.run`` may pass a ``thread_id`` so multi-turn conversations carry
    state across calls. When ``None`` the graph is stateless per-request
    (today's behavior).
    """
    builder: StateGraph = StateGraph(AgentState)
    # LangGraph supports (state, config) -> dict node signatures at runtime,
    # but its public type stubs only enumerate single-arg state callables in
    # the add_node overloads. Each suppression is paired with a passing
    # runtime test in tests/unit/test_braintrust_wrap.py and the eval suite.
    builder.add_node("authorize", authorize_node)  # type: ignore[arg-type]
    builder.add_node("supervisor", supervisor_node)  # type: ignore[arg-type]
    builder.add_node("call_tools", call_tools_node)  # type: ignore[arg-type]
    builder.add_node("generate", generate_node)  # type: ignore[arg-type]
    builder.add_node("verify", verify_node)  # type: ignore[arg-type]
    builder.add_node("log_completed", log_completed_node)  # type: ignore[arg-type]

    builder.set_entry_point("authorize")
    builder.add_conditional_edges(
        "authorize",
        _route_after_authorize,
        {"supervisor": "supervisor", "log_completed": "log_completed"},
    )
    builder.add_edge("supervisor", "call_tools")
    builder.add_conditional_edges(
        "call_tools",
        _route_after_call_tools,
        {"generate": "generate", "log_completed": "log_completed"},
    )
    builder.add_edge("generate", "verify")
    builder.add_edge("verify", "log_completed")
    builder.add_edge("log_completed", END)

    if checkpointer is not None:
        return builder.compile(checkpointer=checkpointer)
    return builder.compile()
