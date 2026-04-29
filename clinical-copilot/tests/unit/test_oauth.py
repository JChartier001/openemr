"""Unit tests for app.auth.oauth.validate_token.

Mocks the OpenEMR introspection endpoint with respx. Covers every claim the
validator checks per BUILD_PLAN.md §B.1.
"""

from __future__ import annotations

import time
from uuid import UUID

import httpx
import pytest
import respx

from app.auth.errors import InvalidTokenError
from app.auth.oauth import REQUIRED_SCOPES, validate_token

INTROSPECTION_URL = "http://openemr/oauth2/default/introspect"
ISSUER = "http://openemr/oauth2/default"
AUDIENCE = "clinical-copilot"
CLIENT_ID = "clinical-copilot"
CLIENT_SECRET = "secret"

PRACTITIONER_UUID = UUID("a1a5e99e-dac7-4542-8220-36f1d28c5477")


def _good_claims(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "active": True,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "exp": int(time.time()) + 3600,
        "scope": " ".join(sorted(REQUIRED_SCOPES)),
        "fhirUser": f"Practitioner/{PRACTITIONER_UUID}",
    }
    base.update(overrides)
    return base


async def _validate(claims: dict[str, object] | None = None, *, status_code: int = 200) -> object:
    body = claims if claims is not None else _good_claims()
    async with respx.mock(base_url="http://openemr") as router:
        router.post("/oauth2/default/introspect").mock(
            return_value=httpx.Response(status_code, json=body)
        )
        async with httpx.AsyncClient() as client:
            return await validate_token(
                "tok",
                introspection_url=INTROSPECTION_URL,
                expected_issuer=ISSUER,
                expected_audience=AUDIENCE,
                client_id=CLIENT_ID,
                client_secret=CLIENT_SECRET,
                http_client=client,
            )


@pytest.mark.asyncio
async def test_happy_path_returns_validated_token() -> None:
    result = await _validate()
    assert result.practitioner_uuid == PRACTITIONER_UUID  # type: ignore[attr-defined]
    assert result.scopes >= REQUIRED_SCOPES  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_empty_token_rejected() -> None:
    async with httpx.AsyncClient() as client:
        with pytest.raises(InvalidTokenError, match="missing token"):
            await validate_token(
                "",
                introspection_url=INTROSPECTION_URL,
                expected_issuer=ISSUER,
                expected_audience=AUDIENCE,
                client_id=CLIENT_ID,
                client_secret=CLIENT_SECRET,
                http_client=client,
            )


@pytest.mark.asyncio
async def test_introspection_non_200_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="HTTP 401"):
        await _validate(status_code=401)


@pytest.mark.asyncio
async def test_inactive_token_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="not active"):
        await _validate(_good_claims(active=False))


@pytest.mark.asyncio
async def test_issuer_mismatch_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="issuer"):
        await _validate(_good_claims(iss="https://attacker.example/oauth"))


@pytest.mark.asyncio
async def test_audience_mismatch_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="audience"):
        await _validate(_good_claims(aud="some-other-app"))


@pytest.mark.asyncio
async def test_audience_list_with_match_accepted() -> None:
    result = await _validate(_good_claims(aud=["other-app", AUDIENCE]))
    assert result.practitioner_uuid == PRACTITIONER_UUID  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_missing_exp_rejected() -> None:
    claims = _good_claims()
    del claims["exp"]
    with pytest.raises(InvalidTokenError, match="exp"):
        await _validate(claims)


@pytest.mark.asyncio
async def test_expired_token_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="expired"):
        await _validate(_good_claims(exp=int(time.time()) - 3600))


@pytest.mark.asyncio
async def test_clock_skew_tolerated() -> None:
    """A token expired 30s ago is still accepted (60s skew window)."""
    result = await _validate(_good_claims(exp=int(time.time()) - 30))
    assert result.practitioner_uuid == PRACTITIONER_UUID  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_missing_scope_rejected() -> None:
    reduced = " ".join(s for s in REQUIRED_SCOPES if s != "user/Patient.read")
    with pytest.raises(InvalidTokenError, match="scopes"):
        await _validate(_good_claims(scope=reduced))


@pytest.mark.asyncio
async def test_missing_fhir_user_rejected() -> None:
    claims = _good_claims()
    del claims["fhirUser"]
    with pytest.raises(InvalidTokenError, match="fhirUser"):
        await _validate(claims)


@pytest.mark.asyncio
async def test_fhir_user_wrong_resource_type_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="fhirUser"):
        await _validate(_good_claims(fhirUser=f"Patient/{PRACTITIONER_UUID}"))


@pytest.mark.asyncio
async def test_fhir_user_malformed_uuid_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="malformed"):
        await _validate(_good_claims(fhirUser="Practitioner/not-a-uuid"))
