"""Unit coverage for the SMART/OpenEMR session store boundary."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.auth.principal import Principal
from app.auth.smart import InMemorySmartSessionStore, SmartSessionStore

PATIENT_UUID = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


def _principal(*, expires_at: datetime) -> Principal:
    return Principal(
        physician_id=42,
        practitioner_uuid=UUID("00000000-0000-0000-0000-000000000000"),
        scopes=frozenset({"openemr-session", "patients/read"}),
        expires_at=expires_at,
    )


def test_in_memory_session_store_matches_contract() -> None:
    store: SmartSessionStore = InMemorySmartSessionStore()

    session_id = store.create_session(
        token="openemr-session",
        principal=_principal(expires_at=datetime.now(UTC) + timedelta(minutes=5)),
        patient_uuid=PATIENT_UUID,
        source="openemr-session",
    )
    session = store.get_session(session_id)

    assert session is not None
    assert session.patient_uuid == PATIENT_UUID
    assert session.source == "openemr-session"


def test_in_memory_session_store_expires_sessions() -> None:
    store = InMemorySmartSessionStore()
    session_id = store.create_session(
        token="openemr-session",
        principal=_principal(expires_at=datetime.now(UTC) - timedelta(seconds=1)),
        patient_uuid=PATIENT_UUID,
        source="openemr-session",
    )

    assert store.get_session(session_id) is None
