"""Unit test for the /whoami route using FastAPI dependency override.

Bypasses OAuth + DB — just verifies the route returns the principal it was
handed by the auth dependency. The full pipeline is covered by integration tests.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from app.auth.principal import Principal
from app.guardrails.auth_middleware import get_authenticated_principal
from app.main import app

FIXED_PRINCIPAL = Principal(
    physician_id=42,
    practitioner_uuid=UUID("a1a5e99e-dac7-4542-8220-36f1d28c5477"),
    scopes=frozenset({"openid", "fhirUser"}),
    expires_at=datetime(2026, 5, 1, tzinfo=UTC),
)


def _override() -> Principal:
    return FIXED_PRINCIPAL


def test_whoami_returns_principal_fields() -> None:
    app.dependency_overrides[get_authenticated_principal] = _override
    try:
        client = TestClient(app)
        response = client.get("/whoami")

        assert response.status_code == 200
        body = response.json()
        assert body["physician_id"] == 42
        assert body["practitioner_uuid"] == "a1a5e99e-dac7-4542-8220-36f1d28c5477"
        assert sorted(body["scopes"]) == ["fhirUser", "openid"]
        assert body["expires_at"].startswith("2026-05-01")
    finally:
        app.dependency_overrides.clear()
