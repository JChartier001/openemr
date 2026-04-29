"""LangGraph StateGraph for the Clinical Co-Pilot agent (BUILD_PLAN.md §E.3).

Five nodes wired in a fixed order with one conditional edge that skips the
data-fetch + LLM steps when authorization fails (the audit trail still has to
be written, so we route to ``log_completed`` instead of raising mid-graph):

    AUTHORIZE -> CALL_TOOLS -> GENERATE -> VERIFY -> LOG_COMPLETED
        |                                              ^
        +--------- auth_failed=True --------------------+

Audit writes are interleaved (BUILD_PLAN §C.4): per-tool events come from
inside each tool, and AUTHORIZE/LOG_COMPLETED frame the request lifecycle.
"""

from __future__ import annotations

from time import monotonic
from typing import Any

from langgraph.graph import END, StateGraph

from app.audit.models import AuditEvent, EventType, VerificationStatus
from app.auth.authorize import is_authorized_by_uuid
from app.guardrails.verify_middleware import verify
from app.tools.allergies import get_allergies
from app.tools.lab_results import get_lab_results
from app.tools.medications import get_medications
from app.tools.patient_summary import get_patient_summary
from app.tools.vitals import get_vitals

from .fallback_response import build_fallback_envelope
from .state import AgentState
from .tool_results import CapturedToolResult, ToolResultLog


async def authorize_node(state: AgentState) -> dict[str, Any]:
    deps = state["deps"]
    await deps["audit_logger"].log(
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
        pool=deps["pool"],
        openemr_tz=deps["openemr_tz"],
    )
    return {"auth_failed": not allowed}


async def call_tools_node(state: AgentState) -> dict[str, Any]:
    deps = state["deps"]
    kwargs: dict[str, Any] = {
        "physician_id": state["physician_id"],
        "patient_uuid": state["patient_uuid"],
        "pool": deps["pool"],
        "fhir_client": deps["fhir_client"],
        "token": state["token"],
        "audit_logger": deps["audit_logger"],
        "request_id": state["request_id"],
        "openemr_tz": deps["openemr_tz"],
    }

    patient = await get_patient_summary(**kwargs)
    labs = await get_lab_results(**kwargs)
    vitals = await get_vitals(**kwargs)
    medications = await get_medications(**kwargs)
    allergies = await get_allergies(**kwargs)

    # Imported here to avoid the circular import that would arise if state.py
    # ran the runtime import.
    from .runner import ToolBundle

    bundle = ToolBundle(
        patient=patient,
        labs=labs,
        vitals=vitals,
        medications=medications,
        allergies=allergies,
    )

    log = ToolResultLog(active_patient_uuid=state["patient_uuid"])
    log.record(
        CapturedToolResult(
            tool_name="get_patient_summary",
            patient_uuid=state["patient_uuid"],
            fhir_resource_type="Patient",
            fhir_resource_ids=(patient["id"],) if patient else (),
        )
    )
    log.record(
        CapturedToolResult(
            tool_name="get_lab_results",
            patient_uuid=state["patient_uuid"],
            fhir_resource_type="Observation",
            fhir_resource_ids=tuple(o["id"] for o in labs if o["id"]),
        )
    )
    log.record(
        CapturedToolResult(
            tool_name="get_vitals",
            patient_uuid=state["patient_uuid"],
            fhir_resource_type="Observation",
            fhir_resource_ids=tuple(o["id"] for o in vitals if o["id"]),
        )
    )
    log.record(
        CapturedToolResult(
            tool_name="get_medications",
            patient_uuid=state["patient_uuid"],
            fhir_resource_type="MedicationRequest",
            fhir_resource_ids=tuple(m["id"] for m in medications if m["id"]),
        )
    )
    log.record(
        CapturedToolResult(
            tool_name="get_allergies",
            patient_uuid=state["patient_uuid"],
            fhir_resource_type="AllergyIntolerance",
            fhir_resource_ids=tuple(a["id"] for a in allergies if a["id"]),
        )
    )
    return {"bundle": bundle, "tool_log": log}


async def generate_node(state: AgentState) -> dict[str, Any]:
    deps = state["deps"]
    envelope = await deps["envelope_generator"](
        state["query"], state["bundle"], state["patient_uuid"]
    )
    return {"raw_envelope": envelope}


async def verify_node(state: AgentState) -> dict[str, Any]:
    result = verify(state["raw_envelope"], state["tool_log"])
    if result.status == VerificationStatus.VERIFIED:
        return {
            "final_envelope": state["raw_envelope"],
            "verification_status": result.status,
            "failure_reasons": result.failures,
        }
    fallback = build_fallback_envelope(_bundle_for_fallback(state["bundle"]))
    return {
        "final_envelope": fallback,
        "verification_status": result.status,
        "failure_reasons": result.failures,
    }


async def log_completed_node(state: AgentState) -> dict[str, Any]:
    deps = state["deps"]
    latency_ms = int((monotonic() - state["start_monotonic"]) * 1000)

    if state.get("auth_failed"):
        await deps["audit_logger"].log(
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

    final = state["final_envelope"]
    verification_status = state["verification_status"]
    failure_reasons = state.get("failure_reasons", ())
    await deps["audit_logger"].log(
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
    return "log_completed" if state.get("auth_failed") else "call_tools"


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
    ]


def build_compiled_graph() -> Any:
    """Compile the StateGraph once. Reuse the result across all requests."""
    builder: StateGraph = StateGraph(AgentState)
    builder.add_node("authorize", authorize_node)
    builder.add_node("call_tools", call_tools_node)
    builder.add_node("generate", generate_node)
    builder.add_node("verify", verify_node)
    builder.add_node("log_completed", log_completed_node)

    builder.set_entry_point("authorize")
    builder.add_conditional_edges(
        "authorize",
        _route_after_authorize,
        {"call_tools": "call_tools", "log_completed": "log_completed"},
    )
    builder.add_edge("call_tools", "generate")
    builder.add_edge("generate", "verify")
    builder.add_edge("verify", "log_completed")
    builder.add_edge("log_completed", END)

    return builder.compile()
