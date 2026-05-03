"""Unit coverage for clinician answer feedback."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from app.auth.principal import Principal
from app.guardrails.auth_middleware import AuthenticatedContext, get_authenticated_context
from app.main import app
from app.observability.braintrust_setup import log_openemr_session_event

PATIENT_UUID = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


class _Acquire:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    async def __aenter__(self) -> _Conn:
        return self.conn

    async def __aexit__(self, *_: object) -> None:
        return None


class _Pool:
    def __init__(self, *, owns_request: bool = True) -> None:
        self.conn = _Conn(owns_request=owns_request)

    def acquire(self) -> _Acquire:
        return _Acquire(self.conn)


class _Conn:
    def __init__(self, *, owns_request: bool) -> None:
        self.owns_request = owns_request
        self.calls: list[tuple[object, ...]] = []

    async def execute(self, *args: object) -> None:
        self.calls.append(args)

    async def fetchval(self, *args: object) -> bool:
        self.calls.append(args)
        return self.owns_request


class _BraintrustLogger:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    def log(self, **event: object) -> str:
        self.events.append(event)
        return "feedback-log-id"


async def _auth_context() -> AuthenticatedContext:
    return AuthenticatedContext(
        principal=Principal(
            physician_id=42,
            practitioner_uuid=UUID("00000000-0000-0000-0000-000000000000"),
            scopes=frozenset({"openemr-session", "patients/read"}),
            expires_at=datetime(2026, 5, 2, tzinfo=UTC),
        ),
        token="openemr-session",
        chart_patient_uuid=PATIENT_UUID,
        source="openemr-session",
    )


def test_feedback_persists_rating() -> None:
    pool = _Pool()
    braintrust_logger = _BraintrustLogger()
    app.state.audit_pool = pool
    app.state.braintrust_logger = braintrust_logger
    app.dependency_overrides[get_authenticated_context] = _auth_context
    try:
        client = TestClient(app)
        response = client.post(
            "/feedback",
            json={
                "request_id": "11111111-1111-1111-1111-111111111111",
                "patient_uuid": str(PATIENT_UUID),
                "rating": "helpful",
                "session_id": "session-1",
                "encounter_id": 100,
                "verification_status": "verified",
                "failure_reasons": [],
            },
        )

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert pool.conn.calls
        assert pool.conn.calls[1][4] == "helpful"
        assert braintrust_logger.events
        event = braintrust_logger.events[0]
        assert event["scores"] == {"user_rating": 1.0}
        assert event["tags"] == ["user_feedback", "helpful"]
        metadata = event["metadata"]
        assert isinstance(metadata, dict)
        assert metadata["request_id"] == "11111111-1111-1111-1111-111111111111"
        assert metadata["physician_id"] == 42
    finally:
        app.dependency_overrides.clear()


def test_openemr_session_event_logs_to_braintrust() -> None:
    braintrust_logger = _BraintrustLogger()

    log_openemr_session_event(
        braintrust_logger,
        event_type="chat",
        request_id=UUID("22222222-2222-2222-2222-222222222222"),
        physician_id=42,
        patient_uuid=PATIENT_UUID,
        session_id="session-1",
        encounter_id=100,
        query="What are the allergies?",
        response="Allergies listed in the chart summary: penicillin.",
        verification_status="verified",
        failure_reasons=[],
        gaps_count=0,
        source_status="complete",
        latency_ms=27,
    )

    assert braintrust_logger.events
    event = braintrust_logger.events[0]
    assert event["tags"] == ["openemr_session", "chat", "verified"]
    assert event["id"] == "chat-22222222-2222-2222-2222-222222222222"
    assert event["input"] == {
        "query": "What are the allergies?",
        "patient_uuid": str(PATIENT_UUID),
        "physician_id": 42,
    }
    assert event["output"] == {
        "response": "Allergies listed in the chart summary: penicillin.",
        "verification_status": "verified",
        "failure_reasons": [],
        "gaps_count": 0,
        "source_status": "complete",
        "latency_ms": 27,
    }


def test_feedback_rejects_patient_switch() -> None:
    app.state.audit_pool = _Pool()
    app.state.braintrust_logger = None
    app.dependency_overrides[get_authenticated_context] = _auth_context
    try:
        client = TestClient(app)
        response = client.post(
            "/feedback",
            json={
                "request_id": "11111111-1111-1111-1111-111111111111",
                "patient_uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                "rating": "helpful",
            },
        )

        assert response.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_feedback_rejects_request_not_owned_by_user() -> None:
    pool = _Pool(owns_request=False)
    app.state.audit_pool = pool
    app.state.braintrust_logger = None
    app.dependency_overrides[get_authenticated_context] = _auth_context
    try:
        client = TestClient(app)
        response = client.post(
            "/feedback",
            json={
                "request_id": "11111111-1111-1111-1111-111111111111",
                "patient_uuid": str(PATIENT_UUID),
                "rating": "helpful",
            },
        )

        assert response.status_code == 403
        assert response.json()["detail"] == (
            "feedback request does not belong to this user and patient"
        )
        assert len(pool.conn.calls) == 1
    finally:
        app.dependency_overrides.clear()
