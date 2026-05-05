"""OAuth2 token validation against OpenEMR's introspection endpoint.

The chat does not maintain a separate login (per ARCHITECTURE.md §4). OpenEMR is the
identity provider; this module validates the SMART/OAuth2 token the physician's browser
presents and extracts the `fhirUser` Practitioner UUID claim.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import httpx

from .errors import InvalidTokenError
from .principal import ValidatedToken

REQUIRED_SCOPES: frozenset[str] = frozenset(
    {
        "user/Patient.read",
        "user/Observation.read",
        "user/MedicationRequest.read",
        "user/AllergyIntolerance.read",
        "user/Condition.read",
        "user/Encounter.read",
        "user/DocumentReference.read",
        "openid",
        "fhirUser",
    }
)

CLOCK_SKEW_SECONDS = 60
INTROSPECTION_TIMEOUT_SECONDS = 5.0


async def validate_token(
    token: str,
    *,
    introspection_url: str,
    expected_issuer: str,
    expected_audience: str,
    client_id: str,
    client_secret: str,
    http_client: httpx.AsyncClient,
) -> ValidatedToken:
    """Validate a bearer token. Raises InvalidToken on any failure.

    Validates: ``active`` true, ``iss`` matches, ``aud`` includes the configured
    audience, ``exp`` not in the past (60s skew), all required scopes present,
    ``fhirUser`` is a well-formed Practitioner UUID.
    """
    if not token:
        raise InvalidTokenError("missing token")

    response = await http_client.post(
        introspection_url,
        data={
            "token": token,
            "token_type_hint": "access_token",
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=INTROSPECTION_TIMEOUT_SECONDS,
    )
    if response.status_code != 200:
        raise InvalidTokenError(f"introspection returned HTTP {response.status_code}")

    try:
        claims = response.json()
    except ValueError as exc:
        raise InvalidTokenError("introspection response was not JSON") from exc

    if not claims.get("active"):
        raise InvalidTokenError("token not active")

    if claims.get("iss") != expected_issuer:
        raise InvalidTokenError("issuer mismatch")

    aud = claims.get("aud")
    if not _audience_matches(aud, expected_audience):
        raise InvalidTokenError("audience mismatch")

    exp = claims.get("exp")
    if exp is None:
        raise InvalidTokenError("missing exp claim")
    now = datetime.now(UTC).timestamp()
    if float(exp) + CLOCK_SKEW_SECONDS < now:
        raise InvalidTokenError("token expired")

    granted_scopes = _parse_scopes(claims.get("scope"))
    missing = REQUIRED_SCOPES - granted_scopes
    if missing:
        raise InvalidTokenError(f"missing required scopes: {sorted(missing)}")

    fhir_user = claims.get("fhirUser") or claims.get("fhir_user")
    if not isinstance(fhir_user, str) or not fhir_user.startswith("Practitioner/"):
        raise InvalidTokenError("fhirUser must be 'Practitioner/{uuid}'")

    raw_uuid = fhir_user.removeprefix("Practitioner/")
    try:
        practitioner_uuid = UUID(raw_uuid)
    except ValueError as exc:
        raise InvalidTokenError("fhirUser UUID is malformed") from exc

    return ValidatedToken(
        practitioner_uuid=practitioner_uuid,
        scopes=granted_scopes,
        expires_at=datetime.fromtimestamp(float(exp), tz=UTC),
    )


def _audience_matches(aud: object, expected: str) -> bool:
    if isinstance(aud, str):
        return aud == expected
    if isinstance(aud, list):
        return expected in aud
    return False


def _parse_scopes(scope_claim: object) -> frozenset[str]:
    if isinstance(scope_claim, str):
        return frozenset(scope_claim.split())
    if isinstance(scope_claim, list):
        return frozenset(str(s) for s in scope_claim)
    return frozenset()
