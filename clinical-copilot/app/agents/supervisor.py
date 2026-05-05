"""Supervisor — the LangGraph router for Week 2's multi-worker topology.

Per W2_ARCHITECTURE.md §5. The Supervisor is *not* the LLM that writes
final answers; it's a small, fast routing decision-maker. On every user
turn it inspects the current state and picks one of:

- ``fhir-tools`` (Week 1 read tools) — the chart hasn't been read yet
  this turn, OR a follow-up needs structured data the agent doesn't have.
- ``intake-extractor`` — a recent ``DocumentReference`` is unread and
  the question would benefit from its contents.
- ``evidence-retriever`` — the answer would make a clinical claim that
  needs guideline backing.
- ``finalize`` — enough context is gathered; route to Generate.

Every decision writes a ``SUPERVISOR_ROUTE`` audit event with a
human-readable rationale (W2_ARCHITECTURE.md §9.2). That's the
"inspectable routing" property the PRD demands.

The Supervisor is mockable: production wires a real chat model through
``init_chat_model``; tests inject a fake chat model that returns a
hardcoded decision.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

from app.audit.logger import AuditLogger
from app.audit.models import AuditEvent, EventType

logger = logging.getLogger(__name__)

NextAction = Literal[
    "fhir_tools",
    "intake_extractor",
    "evidence_retriever",
    "finalize",
    "first_turn_opener",
]


# -- Routing-decision schema -------------------------------------------------


class RoutingDecision(BaseModel):
    """The supervisor's structured output. Strict — extra fields rejected."""

    model_config = ConfigDict(extra="forbid")

    next_action: NextAction = Field(
        description=(
            "Which worker / step runs next: 'fhir_tools' (Week 1 chart "
            "tools), 'intake_extractor' (extract a queued document), "
            "'evidence_retriever' (RAG for guideline backing), "
            "'finalize' (route to Generate), or 'first_turn_opener' "
            "(emit a no-question opener listing unread documents)."
        )
    )
    rationale: str = Field(
        min_length=1,
        description=(
            "One-sentence reason for the decision, in the supervisor's "
            "voice. Logged verbatim to the audit DB for inspectability."
        ),
    )
    document_reference_ids: list[str] = Field(
        default_factory=list,
        description=(
            "When next_action='intake_extractor', the DocumentReference "
            "ids to extract on this hop. Empty for other actions."
        ),
    )
    retrieval_query: str | None = Field(
        default=None,
        description=(
            "When next_action='evidence_retriever', a focused query "
            "string to pass to hybrid_retrieve. Null for other actions."
        ),
    )


# -- State the supervisor sees ----------------------------------------------


@dataclass(frozen=True)
class UnreadDocumentRef:
    """A DocumentReference for the active patient with no current extraction.

    The supervisor uses this to decide whether to route to the
    intake-extractor or to mention the document in a first-turn opener.
    """

    document_reference_id: str
    doc_type: str  # 'lab_pdf' | 'intake_form'
    uploaded_at: str  # ISO date for the prompt's reference


@dataclass(frozen=True)
class SupervisorState:
    """What the supervisor inspects on each routing call.

    Captured by the orchestrator just before invoking the supervisor.
    Frozen so it can't drift while the supervisor is reasoning.
    """

    # The user message (or "" before the first turn — first_turn_opener path).
    user_message: str
    # Whether fhir-tools (Week 1 chart read) has already run this turn.
    fhir_tools_called: bool = False
    # Whether at least one extraction has been performed this turn.
    extractions_loaded: bool = False
    # Whether the evidence-retriever has run this turn.
    evidence_retrieved: bool = False
    # Recent unread DocumentReferences for the active patient (oldest first).
    unread_documents: tuple[UnreadDocumentRef, ...] = ()
    # Whether this is the very first turn of the conversation (no prior user msg).
    is_first_turn: bool = False


# -- Supervisor ------------------------------------------------------------


_SUPERVISOR_PROMPT = """\
You are the Supervisor in a clinical co-pilot agent. You do NOT write
final answers; you decide which worker runs next.

ROUTING RULES (in priority order):

1. **First-turn opener.** If `is_first_turn=true` AND `unread_documents`
   is non-empty AND the user_message is empty (or a generic greeting
   like "hello"), choose `first_turn_opener`. Mention the unread docs
   in the rationale.

2. **Structured-first for intake-style questions.** When the user asks
   about demographics / current meds / allergies / family history and
   `fhir_tools_called=false`, choose `fhir_tools`. Most of those fields
   live in OpenEMR's structured tables — check there first. Only route
   to `intake_extractor` if structured data is missing OR the question
   explicitly references an uploaded document.

3. **Lab questions referencing recent labs.** When the user asks about
   labs and there's an unread `lab_pdf` in `unread_documents`, choose
   `intake_extractor` and put that DocumentReference id in
   `document_reference_ids`. (Cache hits are nearly free, so prefer
   reading the doc over only-chart data when the doc exists.)

4. **Clinical-claim questions need evidence.** If answering well would
   require referencing a clinical threshold, recommendation, or
   guideline, AND `evidence_retrieved=false`, choose
   `evidence_retriever` with a focused `retrieval_query`. Examples that
   need evidence: "what's the A1C target", "should I escalate", "what's
   the threshold for diabetes diagnosis". Examples that DON'T:
   "what was her last A1C", "list current meds".

5. **Sufficient information → finalize.** If `fhir_tools_called=true`
   AND any required document extractions are loaded AND any required
   evidence is retrieved (or the question doesn't need it), choose
   `finalize`. The Generate step will write the response.

OUTPUT: a strict JSON RoutingDecision (`next_action`, `rationale`,
`document_reference_ids`, `retrieval_query`). The rationale is logged
verbatim to the audit DB and read by clinicians during incident review
— write it as one clear sentence explaining WHY you chose this path.
"""


class Supervisor:
    """Wraps a chat model + audit logger to produce routing decisions.

    Tests inject a fake chat model whose ``with_structured_output(...)``
    returns a deterministic RoutingDecision. Production wires a real
    model via ``init_chat_model(settings.llm_model)``.
    """

    def __init__(
        self,
        *,
        chat_model: BaseChatModel,
        audit_logger: AuditLogger | None = None,
        physician_id: int = 0,
    ) -> None:
        self._chat = chat_model
        self._audit = audit_logger
        self._physician_id = physician_id

    async def decide(
        self,
        state: SupervisorState,
        *,
        request_id: UUID | None = None,
        patient_uuid: UUID | None = None,
    ) -> RoutingDecision:
        """Pick next_action; emit a SUPERVISOR_ROUTE audit event.

        Returns the validated RoutingDecision. Raises whatever the chat
        model raises if the call fails — the orchestrator catches and
        falls back to ``finalize``.
        """
        rid = request_id or uuid4()
        # Synthesize the structured-output call. The internal output schema
        # is RoutingDecision exactly (no inner wrapper needed — patient_id /
        # request_id aren't fields the LLM should be inventing).
        structured = self._chat.with_structured_output(RoutingDecision)
        unread_summary = [
            (d.document_reference_id, d.doc_type) for d in state.unread_documents
        ]
        user_payload = (
            f"Current state:\n"
            f"  is_first_turn: {state.is_first_turn}\n"
            f"  fhir_tools_called: {state.fhir_tools_called}\n"
            f"  extractions_loaded: {state.extractions_loaded}\n"
            f"  evidence_retrieved: {state.evidence_retrieved}\n"
            f"  unread_documents: {unread_summary}\n"
            f"\nUser message: {state.user_message!r}\n"
            f"\nDecide next_action and write the rationale."
        )
        messages = [
            SystemMessage(content=_SUPERVISOR_PROMPT),
            HumanMessage(content=user_payload),
        ]
        decision = await structured.ainvoke(messages)
        if not isinstance(decision, RoutingDecision):
            decision = RoutingDecision.model_validate(decision)

        await self._log_route(
            rid=rid,
            patient_uuid=patient_uuid,
            decision=decision,
        )
        return decision

    async def _log_route(
        self,
        *,
        rid: UUID,
        patient_uuid: UUID | None,
        decision: RoutingDecision,
    ) -> None:
        if self._audit is None:
            return
        try:
            await self._audit.log(
                AuditEvent(
                    request_id=rid,
                    event_type=EventType.SUPERVISOR_ROUTE,
                    physician_id=self._physician_id,
                    patient_uuid=patient_uuid,
                    tool_name=decision.next_action,
                    query_text=decision.rationale,  # rationale lives here per audit schema
                )
            )
        except Exception:
            logger.exception(
                "supervisor audit log write failed for action %s",
                decision.next_action,
            )
