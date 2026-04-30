"""FastAPI dependency that resolves an authenticated Principal from a request.

Pipeline (Phase B):
1. Extract the Bearer token from the Authorization header.
2. Validate via OpenEMR OAuth2 introspection (oauth.validate_token).
3. Resolve the practitioner UUID to OpenEMR users.id (identity.resolve_physician_id).

InvalidTokenError -> 401. UnknownPrincipalError -> 403.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from app.auth import identity, oauth
from app.auth.errors import InvalidTokenError, UnknownPrincipalError
from app.auth.principal import Principal
from app.config import Settings, get_settings


async def get_authenticated_principal(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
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
