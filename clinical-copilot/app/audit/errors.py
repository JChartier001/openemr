"""Audit-pipeline exceptions."""

from __future__ import annotations


class AuditError(Exception):
    """Base for audit failures."""


class AuditWriteFailureError(AuditError):
    """Both Postgres and the encrypted fallback queue failed.

    The request handler maps this to HTTP 503 with no PHI in the body.
    Unlogged PHI access is a compliance violation, so the response is blocked.
    """
