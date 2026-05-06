"""Typed state passed between LangGraph nodes (BUILD_PLAN.md §E.3, §H.4).

Per the architecture, the agent flow is an explicit graph. Each node is a
pure function of state -> partial-state-update, so the audit can point to
exactly where in the graph a decision was made and what data was available
at that point.

Cross-module values (ToolBundle, ToolResultLog, CitationEnvelope) are typed
as ``Any`` here so LangGraph's runtime introspection of the TypedDict
doesn't require resolving forward refs in a circular fashion. The concrete
types are checked at the call sites in ``graph.py`` and ``runner.py``.

H.4 split: infrastructure dependencies (DB pools, FHIR client, audit
logger, envelope generator, tool selector) and per-request secrets
(``token``) are NOT in the state — they live in LangGraph's runnable
``config["configurable"]`` so the checkpointer doesn't try to msgpack-
serialize them across turn boundaries. Anything in this state must be
serializable (UUIDs/strings/numbers/lists/dataclasses with primitive
fields).
"""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

from app.audit.models import VerificationStatus


class AgentState(TypedDict, total=False):
    request_id: UUID
    physician_id: int
    patient_uuid: UUID
    encounter_id: int | None
    query: str
    start_monotonic: float

    auth_failed: bool
    supervisor_route: dict[str, Any]
    bundle: Any
    tool_log: Any
    raw_envelope: Any
    final_envelope: Any
    verification_status: VerificationStatus
    failure_reasons: tuple[str, ...]

    # H.2: ReAct loop bookkeeping. Set when the LLM keeps calling tools
    # past `Settings.tool_iteration_cap` — the request fails with
    # ``failure_reason='tool_iteration_cap'`` instead of generating.
    tool_iteration_cap_exceeded: bool
    tool_iterations_used: int

    # H.3: Tools that failed without aborting the request. The agent
    # presents the partial data it did retrieve and surfaces these as
    # "X unavailable: <reason>" notes. Verifier exempts the note text
    # from the numeric/date coverage check.
    gaps: list[Any]

    # Tool names that were actually called during the current turn.
    # Set in call_tools_node. Read by verify_node to gate the
    # completeness check (e.g., "all retrieved meds cited or count
    # presented"): with multi-turn bundle preservation, the cumulative
    # tool_log carries IDs from prior turns whose data the follow-up
    # query may not need to recap. Only enforce completeness for tools
    # the LLM actually re-invoked this turn.
    current_turn_tools: frozenset[str]
