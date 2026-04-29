"""Resolve a Practitioner UUID to OpenEMR ``users.id``.

The OAuth ``fhirUser`` claim returns a Practitioner UUID. Authorization comparisons
need ``users.id``, so this lookup is the bridge. Cached per-process with TTL,
keyed on ``practitioner_uuid``; cache never bleeds across physicians because the key
includes the UUID.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

import aiomysql
from cachetools import TTLCache

from .errors import UnknownPrincipalError

_IDENTITY_CACHE: TTLCache[UUID, int] = TTLCache(maxsize=256, ttl=300)
_IDENTITY_CACHE_LOCK = asyncio.Lock()


async def resolve_physician_id(
    practitioner_uuid: UUID,
    *,
    pool: aiomysql.Pool,
) -> int:
    """Map a Practitioner UUID to ``users.id``. Raises UnknownPrincipal if not found.

    The user must be ``active = 1``; inactive users are treated the same as unknown.
    """
    async with _IDENTITY_CACHE_LOCK:
        cached = _IDENTITY_CACHE.get(practitioner_uuid)
    if cached is not None:
        return cached

    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT id FROM users WHERE uuid = %s AND active = 1",
            (practitioner_uuid.bytes,),
        )
        row = await cur.fetchone()

    if row is None:
        raise UnknownPrincipalError(
            f"no active OpenEMR user for practitioner uuid {practitioner_uuid}"
        )

    physician_id = int(row[0])
    async with _IDENTITY_CACHE_LOCK:
        _IDENTITY_CACHE[practitioner_uuid] = physician_id
    return physician_id


def clear_identity_cache() -> None:
    """Invalidate the in-process identity cache (for tests and on token refresh)."""
    _IDENTITY_CACHE.clear()
