"""FastAPI dependency that resolves an authenticated Principal from a request.

Pipeline (Phase B):
1. Extract the Bearer token from the Authorization header.
2. Validate via OpenEMR OAuth2 introspection (oauth.validate_token).
3. Resolve the practitioner UUID to OpenEMR users.id (identity.resolve_physician_id).

InvalidTokenError -> 401. UnknownPrincipalError -> 403.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Cookie, Depends, Header, HTTPException, Request, status

from app.auth import identity, oauth
from app.auth.errors import InvalidTokenError, UnknownPrincipalError
from app.auth.principal import Principal
from app.config import Settings, get_settings


@dataclass(frozen=True, slots=True)
class AuthenticatedContext:
    principal: Principal
    token: str
    chart_patient_uuid: UUID | None = None
    source: str = "oauth"


async def get_authenticated_principal(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    context = await get_authenticated_context(request, settings, authorization, None)
    return context.principal


async def get_authenticated_context(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
    smart_cookie: Annotated[str | None, Cookie(alias="copilot_session")] = None,
) -> AuthenticatedContext:
    cookie_name = settings.smart_session_cookie
    session_id = (
        smart_cookie
        or request.cookies.get(cookie_name)
        or request.headers.get("x-copilot-session")
    )
    smart_sessions = getattr(request.app.state, "smart_sessions", None)
    if session_id and smart_sessions is not None:
        _enforce_cookie_origin(request, settings)
        session = smart_sessions.get_session(session_id)
        if session is not None:
            return AuthenticatedContext(
                principal=session.principal,
                token=session.token,
                chart_patient_uuid=session.patient_uuid,
                source=session.source,
            )

    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.split(maxsplit=1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header must be 'Bearer <token>'",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = parts[1].strip()

    principal = await _principal_from_token(token, request=request, settings=settings)
    return AuthenticatedContext(principal=principal, token=token)


def _enforce_cookie_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if origin and origin not in settings.cors_allowed_origins:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="origin is not allowed for SMART session cookie authentication",
        )


async def _principal_from_token(
    token: str,
    *,
    request: Request,
    settings: Settings,
) -> Principal:
    try:
        validated = await oauth.validate_token(
            token,
            introspection_url=settings.openemr_oauth_introspection_url,
            expected_issuer=settings.openemr_oauth_issuer,
            expected_audience=settings.openemr_oauth_audience,
            client_id=settings.openemr_oauth_client_id,
            client_secret=settings.openemr_oauth_client_secret,
            http_client=request.app.state.http_client,
        )
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    try:
        physician_id = await identity.resolve_physician_id(
            validated.practitioner_uuid,
            pool=request.app.state.mariadb_pool,
        )
    except UnknownPrincipalError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="principal is not an active OpenEMR user",
        ) from exc

    return Principal(
        physician_id=physician_id,
        practitioner_uuid=validated.practitioner_uuid,
        scopes=validated.scopes,
        expires_at=validated.expires_at,
    )
