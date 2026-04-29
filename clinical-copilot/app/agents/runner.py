"""Agent runner — thin wrapper around the LangGraph StateGraph.

The five-phase flow lives in ``graph.py``. ``Agent.run`` builds the initial
state, invokes the compiled graph, and translates the final state into an
``AgentResponse`` for the FastAPI layer.

NotAuthorizedError is raised here (after the graph completes) rather than
mid-graph so the LOG_COMPLETED node always runs and the audit trail is
intact.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

import aiomysql

from app.audit.logger import AuditLogger
from app.audit.models import VerificationStatus
from app.auth.errors import NotAuthorizedError
from app.tools.allergies import Allergy
from app.tools.fhir_client import FHIRClient
from app.tools.medications import ActiveMedication
from app.tools.patient_summary import PatientSummary

from ._observation_helpers_imported import ObservationEntry
from .llm_envelope import EnvelopeGenerator
from .state import AgentState

logger = logging.getLogger(__name__)


class ToolIterationCapExceededError(Exception):
    """Raised when the ReAct tool-selection loop hits its per-request cap.

    Mapped to HTTP 503 in the FastAPI layer; the audit row records
    ``failure_reason='tool_iteration_cap'``.
    """


@dataclass(slots=True)
class ToolBundle:
    patient: PatientSummary | None
    labs: list[ObservationEntry]
    vitals: list[ObservationEntry]
    medications: list[ActiveMedication]
    allergies: list[Allergy]


@dataclass(frozen=True, slots=True)
class AgentResponse:
    request_id: UUID
    response: str
    citations: list[dict[str, str]]
    verification_status: VerificationStatus
    failure_reasons: tuple[str, ...]
    gaps: tuple[dict[str, str], ...] = ()


class Agent:
    """Compiles the LangGraph once at construction; reuses it per request."""

    def __init__(
        self,
        *,
        pool: aiomysql.Pool,
        fhir_client: FHIRClient,
        audit_logger: AuditLogger,
        openemr_tz: str,
        envelope_generator: EnvelopeGenerator,
        tool_selector: Any | None = None,
        tool_iteration_cap: int = 6,
        compiled_graph: Any | None = None,
    ) -> None:
        self._deps: dict[str, Any] = {
            "pool": pool,
            "fhir_client": fhir_client,
            "audit_logger": audit_logger,
            "openemr_tz": openemr_tz,
            "envelope_generator": envelope_generator,
            "tool_selector": tool_selector,
            "tool_iteration_cap": tool_iteration_cap,
        }
        if compiled_graph is None:
            from .graph import build_compiled_graph

            compiled_graph = build_compiled_graph()
        self._graph = compiled_graph

    async def run(
        self,
        *,
        physician_id: int,
        patient_uuid: UUID,
        token: str,
        query: str,
    ) -> AgentResponse:
        request_id = uuid4()
        initial_state: AgentState = {
            "deps": self._deps,
            "request_id": request_id,
            "physician_id": physician_id,
            "patient_uuid": patient_uuid,
            "token": token,
            "query": query,
            "start_monotonic": monotonic(),
            "auth_failed": False,
        }

        final_state: AgentState = await self._graph.ainvoke(initial_state)

        if final_state.get("auth_failed"):
            raise NotAuthorizedError(
                f"physician {physician_id} not authorized for patient {patient_uuid}"
            )

        if final_state.get("tool_iteration_cap_exceeded"):
            raise ToolIterationCapExceededError(
                f"tool-selection LLM exceeded iteration cap; "
                f"used={final_state.get('tool_iterations_used', 0)}"
            )

        envelope = final_state["final_envelope"]
        gaps = final_state.get("gaps") or []
        return AgentResponse(
            request_id=request_id,
            response=envelope.response,
            citations=[c.model_dump() for c in envelope.citations],
            verification_status=final_state["verification_status"],
            failure_reasons=final_state.get("failure_reasons", ()),
            gaps=tuple(
                {
                    "tool_name": g.tool_name,
                    "reason": g.reason,
                    "exception_class": g.exception_class,
                }
                for g in gaps
            ),
        )
