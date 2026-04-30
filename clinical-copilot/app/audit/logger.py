"""Three-tier audit logger (BUILD_PLAN.md §C.4).

Write order on every event:
1. Postgres ``audit_events`` table.
2. On Postgres failure: encrypted SQLite fallback queue.
3. On both failures: raise AuditWriteFailure -> the FastAPI handler returns 503
   with no PHI in the body. Unlogged PHI access is a compliance violation, so
   the response is blocked rather than served unaudited.

Tool-call audit events are written interleaved with tool execution (Phase D),
not deferred to a final node. This guarantees the trail survives mid-graph
crashes per BUILD_PLAN.md §C.4.
"""

from __future__ import annotations

import logging

import asyncpg

from .errors import AuditWriteFailureError
from .fallback import FallbackQueue
from .models import AuditEvent
from .postgres import insert_audit_event

logger = logging.getLogger(__name__)


class AuditLogger:
    def __init__(self, *, pool: asyncpg.Pool, fallback: FallbackQueue) -> None:
        self._pool = pool
        self._fallback = fallback

    async def log(self, event: AuditEvent) -> None:
        try:
            async with self._pool.acquire() as conn:
                await insert_audit_event(event, conn=conn)
        except Exception:
            logger.warning(
                "audit Postgres write failed, falling back to encrypted queue",
                extra={
                    "request_id": str(event.request_id),
                    "event_type": event.event_type.value,
                },
            )
            try:
                await self._fallback.enqueue(event)
            except Exception as fallback_exc:
                raise AuditWriteFailureError(
                    "audit Postgres + fallback both failed"
                ) from fallback_exc
            return

        # Postgres write succeeded — opportunistically drain any backlog.
        # Replay failure is non-blocking; the next request will try again.
        try:
            replayed = await self._fallback.replay(self._sink)
            if replayed:
                logger.info("replayed %d events from fallback queue", replayed)
        except Exception:
            logger.warning("fallback replay failed; will retry on next event", exc_info=True)

    async def _sink(self, event: AuditEvent) -> None:
        async with self._pool.acquire() as conn:
            await insert_audit_event(event, conn=conn)
