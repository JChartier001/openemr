"""Captured tool results for the verifier.

Every tool invocation during a request appends a CapturedToolResult; the
verification middleware reads these to confirm citations trace to data the
agent actually retrieved (not data the LLM hallucinated).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CapturedToolResult:
    tool_name: str
    patient_uuid: UUID | None
    fhir_resource_type: str | None
    fhir_resource_ids: tuple[str, ...]
    # Raw FHIR resources keyed by id, kept for cross-patient verification and
    # source-existence checks. Restricted to fields the verifier reads.
    resources_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolGap:
    """Records a tool call that failed without aborting the request
    (BUILD_PLAN.md §H.3). The agent presents the partial data it *did*
    retrieve and notes which data is unavailable; the response coverage
    check exempts the gap-note text so the verifier doesn't flag it.

    Attributes:
        tool_name: Audit-canonical name of the failed tool (e.g.,
            ``get_lab_results``).
        reason: One-line failure summary safe to surface in the response
            (e.g., ``"FHIR HTTP 503"``, ``"timeout"``,
            ``"not_authorized"``). Never includes raw exception messages
            with PHI or stack traces.
        exception_class: Class name of the underlying exception, for
            audit/debug only — not surfaced to the physician.
    """

    tool_name: str
    reason: str
    exception_class: str

    def as_note(self) -> str:
        """Human-readable note suitable for inclusion in the response."""
        label = _NOTE_LABEL.get(self.tool_name, self.tool_name)
        return f"{label} unavailable: {self.reason}"


_NOTE_LABEL: dict[str, str] = {
    "get_patient_summary": "Patient summary",
    "get_lab_results": "Labs",
    "get_vitals": "Vitals",
    "get_medications": "Medications",
    "get_allergies": "Allergies",
    "get_recent_orders": "Recent orders",
    "get_pending_results": "Pending results",
    "get_immunizations": "Immunizations",
    "get_recent_documents": "Documents",
    "get_encounter_draft_sources": "Encounter sources",
    "attach_and_extract": "Document extraction",
    "retrieve_guideline_evidence": "Guideline evidence",
}


@dataclass(slots=True)
class ToolResultLog:
    """Mutable accumulator a graph node passes around the request lifecycle."""

    active_patient_uuid: UUID | None = None
    results: list[CapturedToolResult] = field(default_factory=list)
    # Strings extracted directly from tool-call payloads — primarily date
    # strings like ``effective_date`` / ``authored_on`` — that count as
    # verifier-visible "source data" alongside citation values. The LLM
    # may surface a FHIR ``effectiveDateTime`` from a tool result without
    # repeating it in citation values; the date check still passes
    # because the date is in this set.
    #
    # Populated in ``call_tools_node`` when results are captured. Limited
    # to dates today; numerics still require explicit citations because
    # that's how we catch fabrication.
    tool_data_strings: set[str] = field(default_factory=set)

    def record(self, captured: CapturedToolResult) -> None:
        self.results.append(captured)

    def add_data_strings(self, strings: list[str] | tuple[str, ...]) -> None:
        for s in strings:
            if s:
                self.tool_data_strings.add(s)

    def all_resource_ids(self) -> set[tuple[str, str]]:
        """Set of (resource_type, resource_id) pairs across every tool call."""
        return {
            (r.fhir_resource_type or "", rid)
            for r in self.results
            if r.fhir_resource_type
            for rid in r.fhir_resource_ids
        }

    def ids_for_tool(self, tool_name: str) -> set[str]:
        return {
            rid for r in self.results if r.tool_name == tool_name for rid in r.fhir_resource_ids
        }
