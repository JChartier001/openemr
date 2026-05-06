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
import asyncpg

from app.audit.logger import AuditLogger
from app.audit.models import VerificationStatus
from app.auth.authorize import reset_embedded_chart_patient, set_embedded_chart_patient
from app.auth.errors import NotAuthorizedError
from app.tools.allergies import Allergy
from app.tools.documents import DocumentEntry
from app.tools.encounter_sources import EncounterDraftSources
from app.tools.fhir_client import FHIRClient
from app.tools.immunizations import ImmunizationEntry
from app.tools.medications import ActiveMedication
from app.tools.orders import OrderEntry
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


def _default_session_id(physician_id: int, openemr_tz: str) -> str:
    """Default thread_id for multi-turn checkpointing (BUILD_PLAN §H.4):
    each physician gets one session per clinic day in the OpenEMR
    timezone."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo(openemr_tz)).date().isoformat()
    return f"{physician_id}:{today}"


@dataclass(slots=True)
class ToolBundle:
    patient: PatientSummary | None
    labs: list[ObservationEntry]
    vitals: list[ObservationEntry]
    medications: list[ActiveMedication]
    allergies: list[Allergy]
    immunizations: list[ImmunizationEntry] | None = None
    recent_documents: list[DocumentEntry] | None = None
    encounter_sources: EncounterDraftSources | None = None
    recent_orders: list[OrderEntry] | None = None
    pending_results: list[OrderEntry] | None = None
    document_extractions: list[dict[str, Any]] | None = None
    guideline_evidence: list[dict[str, Any]] | None = None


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
        checkpointer: Any | None = None,
        compiled_graph: Any | None = None,
        extraction_pool: asyncpg.Pool | None = None,
        extraction_strategy_version: str = "w2_mvp_v1",
        vlm_model: str | None = None,
        document_extractor: Any | None = None,
        guideline_corpus_path: str = "rag/corpus/guidelines.jsonl",
        openemr_session_document_url: str | None = None,
        openemr_session_document_secret: str | None = None,
        http_client: Any | None = None,
    ) -> None:
        # Infrastructure deps go via runnable config (not state) so the
        # checkpointer doesn't try to msgpack-serialize them across turns.
        self._runtime: dict[str, Any] = {
            "pool": pool,
            "fhir_client": fhir_client,
            "audit_logger": audit_logger,
            "openemr_tz": openemr_tz,
            "envelope_generator": envelope_generator,
            "tool_selector": tool_selector,
            "tool_iteration_cap": tool_iteration_cap,
            "extraction_pool": extraction_pool,
            "extraction_strategy_version": extraction_strategy_version,
            "vlm_model": vlm_model,
            "document_extractor": document_extractor,
            "guideline_corpus_path": guideline_corpus_path,
            "openemr_session_document_url": openemr_session_document_url,
            "openemr_session_document_secret": openemr_session_document_secret,
            "http_client": http_client,
        }
        self._openemr_tz = openemr_tz
        self._checkpointer_enabled = checkpointer is not None
        if compiled_graph is None:
            from .graph import build_compiled_graph

            compiled_graph = build_compiled_graph(checkpointer=checkpointer)
        self._graph = compiled_graph

    async def run(
        self,
        *,
        physician_id: int,
        patient_uuid: UUID,
        token: str,
        query: str,
        session_id: str | None = None,
        chart_patient_uuid: UUID | None = None,
        encounter_id: int | None = None,
    ) -> AgentResponse:
        context_token = set_embedded_chart_patient(chart_patient_uuid)
        try:
            return await self._run_with_auth_context(
                physician_id=physician_id,
                patient_uuid=patient_uuid,
                token=token,
                query=query,
                session_id=session_id,
                encounter_id=encounter_id,
            )
        finally:
            reset_embedded_chart_patient(context_token)

    async def _run_with_auth_context(
        self,
        *,
        physician_id: int,
        patient_uuid: UUID,
        token: str,
        query: str,
        session_id: str | None = None,
        encounter_id: int | None = None,
    ) -> AgentResponse:
        request_id = uuid4()
        initial_state: AgentState = {
            "request_id": request_id,
            "physician_id": physician_id,
            "patient_uuid": patient_uuid,
            "encounter_id": encounter_id,
            "query": query,
            "start_monotonic": monotonic(),
            "auth_failed": False,
        }

        # Per-request runtime context: deps + the OAuth token. Not in state
        # so it isn't persisted across turns by the checkpointer.
        runtime = {**self._runtime, "token": token}
        configurable: dict[str, Any] = {"runtime": runtime}
        if self._checkpointer_enabled:
            thread_id = session_id or _default_session_id(physician_id, self._openemr_tz)
            configurable["thread_id"] = thread_id

        final_state: AgentState = await self._graph.ainvoke(
            initial_state, config={"configurable": configurable}
        )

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
            citations=[c.model_dump(exclude_none=True) for c in envelope.citations],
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
