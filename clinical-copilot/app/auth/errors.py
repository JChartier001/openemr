"""Auth failure exceptions.

Distinct types so the FastAPI layer can map them to the right HTTP status:
- InvalidTokenError      -> 401 Unauthorized
- UnknownPrincipalError  -> 403 Forbidden  (token valid, user inactive/unknown)
- NotAuthorizedError     -> 403 Forbidden  (principal lacks access to a patient)
"""

from __future__ import annotations


class AuthError(Exception):
    """Base for all auth failures."""


class InvalidTokenError(AuthError):
    """OAuth2 introspection rejected the token or required claims are missing."""


class UnknownPrincipalError(AuthError):
    """Token validated, but the practitioner UUID maps to no active OpenEMR user."""


class NotAuthorizedError(AuthError):
    """Authenticated principal lacks access to the requested patient."""
