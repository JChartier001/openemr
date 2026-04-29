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


@dataclass(slots=True)
class ToolResultLog:
    """Mutable accumulator a graph node passes around the request lifecycle."""

    active_patient_uuid: UUID | None = None
    results: list[CapturedToolResult] = field(default_factory=list)

    def record(self, captured: CapturedToolResult) -> None:
        self.results.append(captured)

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
