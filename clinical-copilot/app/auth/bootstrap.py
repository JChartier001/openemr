"""OpenEMR session bootstrap assertion verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID


class BootstrapAssertionError(ValueError):
    """Bootstrap assertion is missing, malformed, expired, or unsigned."""


@dataclass(frozen=True, slots=True)
class BootstrapAssertion:
    patient_uuid: UUID
    pid: int
    encounter_id: int | None
    physician_id: int
    username: str
    nonce: str
    expires_at: datetime


OPENEMR_SESSION_TOKEN = "openemr-session"  # noqa: S105 - sentinel, not a credential.


class BootstrapNonceReplayError(ValueError):
    """Bootstrap assertion nonce was already consumed."""


class ConsumedBootstrapNonceStore:
    """In-memory consumed nonce store for single-process local deployments."""

    def __init__(self) -> None:
        self._consumed: dict[str, datetime] = {}

    def consume(self, nonce: str, *, expires_at: datetime) -> None:
        self._prune()
        if nonce in self._consumed:
            raise BootstrapNonceReplayError("bootstrap assertion replayed")
        self._consumed[nonce] = expires_at

    def _prune(self) -> None:
        now = datetime.now(UTC)
        for nonce, expires_at in list(self._consumed.items()):
            if expires_at < now:
                self._consumed.pop(nonce, None)


def verify_bootstrap_assertion(assertion: str, *, secret: str) -> BootstrapAssertion:
    parts = assertion.split(".", maxsplit=1)
    if len(parts) != 2:
        raise BootstrapAssertionError("malformed assertion")
    payload_b64, signature_b64 = parts
    expected = _b64url(
        hmac.new(secret.encode(), payload_b64.encode(), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(signature_b64, expected):
        raise BootstrapAssertionError("invalid signature")
    try:
        payload = json.loads(_b64url_decode(payload_b64))
        patient_uuid = UUID(str(payload["patient_uuid"]))
        pid = int(payload["pid"])
        encounter_id_value = payload.get("encounter_id")
        encounter_id = int(encounter_id_value) if encounter_id_value else None
        physician_id = int(payload["physician_id"])
        username = str(payload["username"])
        nonce = str(payload["nonce"])
        expires_at = datetime.fromtimestamp(int(payload["exp"]), tz=UTC)
    except (KeyError, TypeError, ValueError) as exc:
        raise BootstrapAssertionError("invalid payload") from exc
    if not nonce:
        raise BootstrapAssertionError("invalid payload")
    if expires_at < datetime.now(UTC):
        raise BootstrapAssertionError("expired assertion")
    return BootstrapAssertion(
        patient_uuid=patient_uuid,
        pid=pid,
        encounter_id=encounter_id,
        physician_id=physician_id,
        username=username,
        nonce=nonce,
        expires_at=expires_at,
    )


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _b64url_decode(value: str) -> str:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding).decode()
