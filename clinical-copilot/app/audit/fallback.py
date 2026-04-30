"""Encrypted fallback queue for audit events when Postgres is unreachable.

Fernet encrypts the **payload column** (the AuditEvent JSON), not the SQLite file
itself. Plaintext columns hold only what's needed for replay ordering and
queue-depth metrics:
- ``id``: monotonic primary key
- ``enqueued_at``: timestamp for FIFO replay ordering
- ``replay_attempts``: counter; the row is preserved even if replay fails
- ``payload``: Fernet ciphertext

The SQLite file is stored at the configured path with mode 0600 on a volume
not exposed outside the container.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .models import AuditEvent

_INIT_SQL = """
CREATE TABLE IF NOT EXISTS fallback_queue (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    enqueued_at     TIMESTAMP NOT NULL,
    payload         BLOB NOT NULL,
    replay_attempts INTEGER NOT NULL DEFAULT 0
)
"""


class FallbackQueue:
    def __init__(self, path: str | Path, fernet_key: bytes | str) -> None:
        self._path = Path(path)
        self._fernet = Fernet(fernet_key)
        self._lock = asyncio.Lock()
        self._init_db()

    def _init_db(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._path) as conn:
            conn.execute(_INIT_SQL)
            conn.commit()
        os.chmod(self._path, 0o600)

    async def enqueue(self, event: AuditEvent) -> None:
        ciphertext = self._fernet.encrypt(event.to_json().encode("utf-8"))
        enqueued_at = datetime.now(UTC)
        async with self._lock:
            await asyncio.to_thread(self._enqueue_sync, ciphertext, enqueued_at)

    def _enqueue_sync(self, ciphertext: bytes, enqueued_at: datetime) -> None:
        with sqlite3.connect(self._path) as conn:
            conn.execute(
                "INSERT INTO fallback_queue (enqueued_at, payload) VALUES (?, ?)",
                (enqueued_at.isoformat(), ciphertext),
            )
            conn.commit()

    async def depth(self) -> int:
        return await asyncio.to_thread(self._depth_sync)

    def _depth_sync(self) -> int:
        with sqlite3.connect(self._path) as conn:
            row = conn.execute("SELECT COUNT(*) FROM fallback_queue").fetchone()
        return int(row[0]) if row else 0

    async def replay(self, sink: Callable[[AuditEvent], Awaitable[None]]) -> int:
        """Drain the queue in FIFO order through ``sink``. Returns number replayed.

        On sink failure the row is left in place and the loop stops; subsequent
        calls retry. ``replay_attempts`` is incremented so operators can spot
        rows that consistently fail.
        """
        replayed = 0
        async with self._lock:
            while True:
                row = await asyncio.to_thread(self._peek_sync)
                if row is None:
                    break
                row_id, enqueued_at_str, ciphertext = row
                try:
                    plaintext = self._fernet.decrypt(ciphertext)
                except InvalidToken:
                    await asyncio.to_thread(self._delete_sync, row_id)
                    continue
                event = AuditEvent.from_json(plaintext.decode("utf-8"))
                event_with_enqueue = self._with_enqueued_at(event, enqueued_at_str)
                try:
                    await sink(event_with_enqueue)
                except Exception:
                    await asyncio.to_thread(self._increment_attempts_sync, row_id)
                    raise
                await asyncio.to_thread(self._delete_sync, row_id)
                replayed += 1
        return replayed

    def _peek_sync(self) -> tuple[int, str, bytes] | None:
        with sqlite3.connect(self._path) as conn:
            row = conn.execute(
                "SELECT id, enqueued_at, payload FROM fallback_queue " "ORDER BY id ASC LIMIT 1"
            ).fetchone()
        return row if row is None else (int(row[0]), str(row[1]), bytes(row[2]))

    def _delete_sync(self, row_id: int) -> None:
        with sqlite3.connect(self._path) as conn:
            conn.execute("DELETE FROM fallback_queue WHERE id = ?", (row_id,))
            conn.commit()

    def _increment_attempts_sync(self, row_id: int) -> None:
        with sqlite3.connect(self._path) as conn:
            conn.execute(
                "UPDATE fallback_queue SET replay_attempts = replay_attempts + 1 " "WHERE id = ?",
                (row_id,),
            )
            conn.commit()

    @staticmethod
    def _with_enqueued_at(event: AuditEvent, enqueued_at_str: str) -> AuditEvent:
        from dataclasses import replace

        return replace(event, enqueued_at=datetime.fromisoformat(enqueued_at_str))
