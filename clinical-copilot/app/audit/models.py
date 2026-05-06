"""Audit event model.

Mirrors `clinical-copilot/sql/audit_init.sql` exactly. Frozen dataclass so an
event captured early in the request lifecycle can't be mutated mid-flight.

PHI minimization (BUILD_PLAN.md §C.5):
- Logged: physician_id, patient_uuid, query text, tool name, FHIR resource type,
  resource IDs, count, latency, token counts, cost, verification status, and
  the response text already shown to the physician.
- NOT logged here: raw FHIR resource bodies, free-text DocumentReference content,
  OAuth bearer tokens, MariaDB row contents beyond IDs.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.privacy.phi_scrubber import scrub_phi_text


class EventType(StrEnum):
    REQUEST_STARTED = "request_started"
    TOOL_CALL = "tool_call"
    REQUEST_COMPLETED = "request_completed"
    REQUEST_FAILED = "request_failed"
    EXTRACTION_CREATED = "extraction_created"
    EXTRACTION_REPLACED = "extraction_replaced"
    EXTRACTION_FAILED = "extraction_failed"
    UNSUPPORTED_FORMAT = "unsupported_format"
    RAG_RETRIEVED = "rag_retrieved"
    SUPERVISOR_ROUTE = "supervisor_route"


class VerificationStatus(StrEnum):
    VERIFIED = "verified"
    UNABLE_TO_VERIFY = "unable_to_verify"
    CONFLICTING = "conflicting"
    BLOCKED = "blocked"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class AuditEvent:
    request_id: UUID
    event_type: EventType
    physician_id: int
    patient_uuid: UUID | None = None
    query_text: str | None = None
    tool_name: str | None = None
    fhir_resource_type: str | None = None
    fhir_resource_ids: tuple[str, ...] | None = None
    resource_count: int | None = None
    response_text: str | None = None
    verification_status: VerificationStatus | None = None
    latency_ms: int | None = None
    token_input: int | None = None
    token_output: int | None = None
    cost_usd: Decimal | None = None
    failure_reason: str | None = None
    # Populated when an event is replayed from the fallback queue. None for
    # events that haven't yet been persisted.
    enqueued_at: datetime | None = field(default=None, compare=False)

    def to_db_params(self) -> dict[str, Any]:
        """Map to asyncpg-friendly param dict matching audit_init.sql columns."""
        return {
            "request_id": self.request_id,
            "event_type": self.event_type.value,
            "physician_id": self.physician_id,
            "patient_uuid": self.patient_uuid,
            "query_text": scrub_phi_text(self.query_text),
            "tool_name": self.tool_name,
            "fhir_resource_type": self.fhir_resource_type,
            "fhir_resource_ids": (
                list(self.fhir_resource_ids) if self.fhir_resource_ids is not None else None
            ),
            "resource_count": self.resource_count,
            "response_text": scrub_phi_text(self.response_text),
            "verification_status": (
                self.verification_status.value if self.verification_status is not None else None
            ),
            "latency_ms": self.latency_ms,
            "token_input": self.token_input,
            "token_output": self.token_output,
            "cost_usd": self.cost_usd,
            "failure_reason": scrub_phi_text(self.failure_reason),
        }

    def to_json(self) -> str:
        """Serialize for the encrypted fallback queue payload."""
        d = asdict(self)
        d["request_id"] = str(self.request_id)
        d["event_type"] = self.event_type.value
        d["query_text"] = scrub_phi_text(self.query_text)
        d["response_text"] = scrub_phi_text(self.response_text)
        d["failure_reason"] = scrub_phi_text(self.failure_reason)
        if self.patient_uuid is not None:
            d["patient_uuid"] = str(self.patient_uuid)
        if self.fhir_resource_ids is not None:
            d["fhir_resource_ids"] = list(self.fhir_resource_ids)
        if self.verification_status is not None:
            d["verification_status"] = self.verification_status.value
        if self.cost_usd is not None:
            d["cost_usd"] = str(self.cost_usd)
        if self.enqueued_at is not None:
            d["enqueued_at"] = self.enqueued_at.isoformat()
        return json.dumps(d, default=str, sort_keys=True)

    @classmethod
    def from_json(cls, payload: str) -> AuditEvent:
        d = json.loads(payload)
        return cls(
            request_id=UUID(d["request_id"]),
            event_type=EventType(d["event_type"]),
            physician_id=int(d["physician_id"]),
            patient_uuid=UUID(d["patient_uuid"]) if d.get("patient_uuid") else None,
            query_text=d.get("query_text"),
            tool_name=d.get("tool_name"),
            fhir_resource_type=d.get("fhir_resource_type"),
            fhir_resource_ids=(
                tuple(d["fhir_resource_ids"]) if d.get("fhir_resource_ids") is not None else None
            ),
            resource_count=d.get("resource_count"),
            response_text=d.get("response_text"),
            verification_status=(
                VerificationStatus(d["verification_status"])
                if d.get("verification_status")
                else None
            ),
            latency_ms=d.get("latency_ms"),
            token_input=d.get("token_input"),
            token_output=d.get("token_output"),
            cost_usd=Decimal(d["cost_usd"]) if d.get("cost_usd") is not None else None,
            failure_reason=d.get("failure_reason"),
            enqueued_at=datetime.fromisoformat(d["enqueued_at"]) if d.get("enqueued_at") else None,
        )
