"""Unit coverage for OpenEMR embedded-session bootstrap assertions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.auth.bootstrap import (
    BootstrapAssertionError,
    BootstrapNonceReplayError,
    ConsumedBootstrapNonceStore,
    verify_bootstrap_assertion,
)

SECRET = "test-bootstrap-secret"
PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


def _assertion(payload: dict[str, object], *, secret: str = SECRET) -> str:
    payload_json = json.dumps(payload, separators=(",", ":")).encode()
    payload_part = base64.urlsafe_b64encode(payload_json).rstrip(b"=").decode()
    signature = hmac.new(secret.encode(), payload_part.encode(), hashlib.sha256).digest()
    signature_part = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return f"{payload_part}.{signature_part}"


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "patient_uuid": str(PATIENT),
        "pid": 2,
        "encounter_id": 17,
        "physician_id": 6,
        "username": "clinician",
        "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
        "nonce": "abc123",
    }
    payload.update(overrides)
    return payload


def test_verify_bootstrap_assertion_accepts_valid_signed_payload() -> None:
    verified = verify_bootstrap_assertion(_assertion(_payload()), secret=SECRET)

    assert verified.patient_uuid == PATIENT
    assert verified.pid == 2
    assert verified.encounter_id == 17
    assert verified.physician_id == 6
    assert verified.username == "clinician"
    assert verified.nonce == "abc123"


def test_verify_bootstrap_assertion_allows_missing_encounter() -> None:
    verified = verify_bootstrap_assertion(
        _assertion(_payload(encounter_id=None)),
        secret=SECRET,
    )

    assert verified.encounter_id is None


def test_verify_bootstrap_assertion_rejects_tampered_signature() -> None:
    assertion = _assertion(_payload())
    tampered = assertion.rsplit(".", maxsplit=1)[0] + ".invalid"

    with pytest.raises(BootstrapAssertionError, match="invalid signature"):
        verify_bootstrap_assertion(tampered, secret=SECRET)


def test_verify_bootstrap_assertion_rejects_expired_payload() -> None:
    assertion = _assertion(
        _payload(exp=int((datetime.now(UTC) - timedelta(seconds=1)).timestamp()))
    )

    with pytest.raises(BootstrapAssertionError, match="expired assertion"):
        verify_bootstrap_assertion(assertion, secret=SECRET)


def test_verify_bootstrap_assertion_rejects_invalid_payload() -> None:
    assertion = _assertion(_payload(patient_uuid="not-a-uuid"))

    with pytest.raises(BootstrapAssertionError, match="invalid payload"):
        verify_bootstrap_assertion(assertion, secret=SECRET)


def test_verify_bootstrap_assertion_rejects_missing_nonce() -> None:
    payload = _payload()
    payload.pop("nonce")

    with pytest.raises(BootstrapAssertionError, match="invalid payload"):
        verify_bootstrap_assertion(_assertion(payload), secret=SECRET)


def test_verify_bootstrap_assertion_rejects_malformed_assertion() -> None:
    with pytest.raises(BootstrapAssertionError, match="malformed assertion"):
        verify_bootstrap_assertion("not-an-assertion", secret=SECRET)


def test_consumed_nonce_store_rejects_replay() -> None:
    verified = verify_bootstrap_assertion(_assertion(_payload()), secret=SECRET)
    store = ConsumedBootstrapNonceStore()

    store.consume(verified.nonce, expires_at=verified.expires_at)

    with pytest.raises(BootstrapNonceReplayError, match="replayed"):
        store.consume(verified.nonce, expires_at=verified.expires_at)
