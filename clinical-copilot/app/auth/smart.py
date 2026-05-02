"""SMART EHR launch helpers and in-memory session store.

This is intentionally small: production deployments should back this with a
shared encrypted store before running multiple app workers.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from app.auth.principal import Principal


@dataclass(frozen=True, slots=True)
class PendingLaunch:
    launch: str | None
    iss: str | None
    patient_uuid: UUID | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SmartSession:
    token: str
    principal: Principal
    patient_uuid: UUID | None
    created_at: datetime
    source: str = "smart"


class SmartSessionStore(Protocol):
    """Storage contract for SMART/OpenEMR Co-Pilot sessions."""

    def create_pending(
        self,
        *,
        launch: str | None,
        iss: str | None,
        patient_uuid: UUID | None,
    ) -> str: ...

    def consume_pending(self, state: str) -> PendingLaunch | None: ...

    def create_session(
        self,
        *,
        token: str,
        principal: Principal,
        patient_uuid: UUID | None,
        source: str = "smart",
    ) -> str: ...

    def get_session(self, session_id: str | None) -> SmartSession | None: ...


class InMemorySmartSessionStore:
    """Process-local SMART launch/session storage for local development."""

    def __init__(self) -> None:
        self._pending: dict[str, PendingLaunch] = {}
        self._sessions: dict[str, SmartSession] = {}

    def create_pending(
        self,
        *,
        launch: str | None,
        iss: str | None,
        patient_uuid: UUID | None,
    ) -> str:
        state = secrets.token_urlsafe(32)
        self._pending[state] = PendingLaunch(
            launch=launch,
            iss=iss,
            patient_uuid=patient_uuid,
            created_at=datetime.now(UTC),
        )
        self._prune()
        return state

    def consume_pending(self, state: str) -> PendingLaunch | None:
        self._prune()
        return self._pending.pop(state, None)

    def create_session(
        self,
        *,
        token: str,
        principal: Principal,
        patient_uuid: UUID | None,
        source: str = "smart",
    ) -> str:
        session_id = secrets.token_urlsafe(32)
        self._sessions[session_id] = SmartSession(
            token=token,
            principal=principal,
            patient_uuid=patient_uuid,
            created_at=datetime.now(UTC),
            source=source,
        )
        self._prune()
        return session_id

    def get_session(self, session_id: str | None) -> SmartSession | None:
        self._prune()
        if not session_id:
            return None
        session = self._sessions.get(session_id)
        if session is None:
            return None
        if session.principal.expires_at < datetime.now(UTC):
            self._sessions.pop(session_id, None)
            return None
        return session

    def _prune(self) -> None:
        now = datetime.now(UTC)
        pending_cutoff = now - timedelta(minutes=10)
        for state, pending in list(self._pending.items()):
            if pending.created_at < pending_cutoff:
                self._pending.pop(state, None)
        for session_id, session in list(self._sessions.items()):
            if session.principal.expires_at < now:
                self._sessions.pop(session_id, None)


def patient_uuid_from_token_response(payload: dict[str, Any]) -> UUID | None:
    patient = payload.get("patient")
    if not isinstance(patient, str) or not patient:
        return None
    try:
        return UUID(patient)
    except ValueError:
        return None
