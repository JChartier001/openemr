"""Phase B integration tests — identity resolution against the live MariaDB.

Uses the copilot_readonly user provisioned in Phase A. Confirms the column-scoped
grants are sufficient for the lookup and that the resolver enforces ``active=1``.
"""

from __future__ import annotations

import asyncio
import os
from uuid import UUID

import pytest

from app.auth.errors import UnknownPrincipalError
from app.auth.identity import clear_identity_cache, resolve_physician_id
from app.db.readonly import create_readonly_pool

pytestmark = pytest.mark.integration

# Synthea/dev fixtures — these UUIDs are stable across compose recreations because
# they are seeded by OpenEMR's installer. See `users` table in the dev MariaDB.
PHYSICIAN_USER_UUID = UUID("a1a5e99e-dad4-4713-b60b-1dbb09c328f0")  # username 'physician'
PHYSICIAN_USER_ID = 6
INACTIVE_USER_UUID = UUID("a1a5e99e-dacb-4d2b-a1ce-451fb17c3415")  # 'phimail-service', active=0


def _dsn() -> str:
    return os.environ.get(
        "COPILOT_MARIADB_DSN",
        "mysql://copilot_readonly:copilot_dev_password@mysql:3306/openemr",
    )


def test_resolve_known_active_physician() -> None:
    async def _run() -> int:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_identity_cache()
            return await resolve_physician_id(PHYSICIAN_USER_UUID, pool=pool)
        finally:
            pool.close()
            await pool.wait_closed()

    assert asyncio.run(_run()) == PHYSICIAN_USER_ID


def test_resolve_unknown_uuid_raises() -> None:
    async def _run() -> None:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_identity_cache()
            await resolve_physician_id(
                UUID("00000000-0000-0000-0000-000000000000"),
                pool=pool,
            )
        finally:
            pool.close()
            await pool.wait_closed()

    with pytest.raises(UnknownPrincipalError):
        asyncio.run(_run())


def test_resolve_inactive_user_raises() -> None:
    async def _run() -> None:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_identity_cache()
            await resolve_physician_id(INACTIVE_USER_UUID, pool=pool)
        finally:
            pool.close()
            await pool.wait_closed()

    with pytest.raises(UnknownPrincipalError):
        asyncio.run(_run())


def test_resolve_caches_subsequent_calls() -> None:
    async def _run() -> tuple[int, int]:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_identity_cache()
            first = await resolve_physician_id(PHYSICIAN_USER_UUID, pool=pool)
            # Second call should hit the cache; we don't directly observe that, but
            # we verify the result is identical and the call doesn't blow up.
            second = await resolve_physician_id(PHYSICIAN_USER_UUID, pool=pool)
            return first, second
        finally:
            pool.close()
            await pool.wait_closed()

    first, second = asyncio.run(_run())
    assert first == second == PHYSICIAN_USER_ID
