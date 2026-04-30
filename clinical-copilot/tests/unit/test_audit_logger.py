"""Unit tests for the three-tier AuditLogger (BUILD_PLAN §C.4).

Mocks asyncpg.Pool to drive the three branches:
- Postgres OK -> single insert, fallback untouched.
- Postgres fail -> fallback.enqueue called.
- Postgres fail + fallback.enqueue fail -> AuditWriteFailure raised.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from cryptography.fernet import Fernet

from app.audit.errors import AuditWriteFailureError
from app.audit.fallback import FallbackQueue
from app.audit.logger import AuditLogger
from app.audit.models import AuditEvent, EventType


def _event() -> AuditEvent:
    return AuditEvent(
        request_id=UUID("33333333-3333-3333-3333-333333333333"),
        event_type=EventType.REQUEST_STARTED,
        physician_id=6,
    )


class _FakeConn:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.execute = AsyncMock(side_effect=RuntimeError("postgres down") if fail else None)


class _FakePool:
    def __init__(self, *, fail: bool = False) -> None:
        self._conn = _FakeConn(fail=fail)

    @asynccontextmanager
    async def acquire(self) -> object:
        yield self._conn


@pytest.mark.asyncio
async def test_postgres_success_does_not_touch_fallback(tmp_path: Path) -> None:
    fallback = FallbackQueue(tmp_path / "fallback.db", Fernet.generate_key())
    logger = AuditLogger(pool=_FakePool(fail=False), fallback=fallback)  # type: ignore[arg-type]

    await logger.log(_event())

    assert await fallback.depth() == 0


@pytest.mark.asyncio
async def test_postgres_failure_routes_to_fallback(tmp_path: Path) -> None:
    fallback = FallbackQueue(tmp_path / "fallback.db", Fernet.generate_key())
    logger = AuditLogger(pool=_FakePool(fail=True), fallback=fallback)  # type: ignore[arg-type]

    await logger.log(_event())

    assert await fallback.depth() == 1


@pytest.mark.asyncio
async def test_double_failure_raises_audit_write_failure(tmp_path: Path) -> None:
    fallback = FallbackQueue(tmp_path / "fallback.db", Fernet.generate_key())
    fallback.enqueue = AsyncMock(side_effect=OSError("disk full"))  # type: ignore[method-assign]

    logger = AuditLogger(pool=_FakePool(fail=True), fallback=fallback)  # type: ignore[arg-type]

    with pytest.raises(AuditWriteFailureError):
        await logger.log(_event())
