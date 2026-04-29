"""Auth value objects."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ValidatedToken:
    """OAuth2 introspection succeeded and required claims are present."""

    practitioner_uuid: UUID
    scopes: frozenset[str]
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated physician — token validated AND mapped to OpenEMR users.id."""

    physician_id: int
    practitioner_uuid: UUID
    scopes: frozenset[str]
    expires_at: datetime
