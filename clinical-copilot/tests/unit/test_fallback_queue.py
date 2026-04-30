"""Unit tests for the encrypted fallback queue.

Confirms the critical correctness property from BUILD_PLAN §C.3: Fernet encrypts
the **payload column**, not the SQLite file. Plaintext metadata (id, enqueued_at,
replay_attempts) is preserved for ordering and operations.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import UUID

import pytest
from cryptography.fernet import Fernet

from app.audit.fallback import FallbackQueue
from app.audit.models import AuditEvent, EventType


def _event(uuid_suffix: str) -> AuditEvent:
    return AuditEvent(
        request_id=UUID(f"00000000-0000-0000-0000-{uuid_suffix:0>12}"),
        event_type=EventType.REQUEST_STARTED,
        physician_id=42,
        query_text="phi-bearing query that must not appear in plaintext",
    )


@pytest.fixture
def queue(tmp_path: Path) -> FallbackQueue:
    return FallbackQueue(tmp_path / "fallback.db", Fernet.generate_key())


@pytest.mark.asyncio
async def test_enqueue_and_replay_round_trip(queue: FallbackQueue) -> None:
    received: list[AuditEvent] = []

    async def sink(event: AuditEvent) -> None:
        received.append(event)

    await queue.enqueue(_event("1"))
    await queue.enqueue(_event("2"))
    assert await queue.depth() == 2

    replayed = await queue.replay(sink)

    assert replayed == 2
    assert [e.request_id for e in received] == [
        UUID("00000000-0000-0000-0000-000000000001"),
        UUID("00000000-0000-0000-0000-000000000002"),
    ]
    assert await queue.depth() == 0


@pytest.mark.asyncio
async def test_payload_column_is_ciphertext_at_rest(
    tmp_path: Path,
    queue: FallbackQueue,
) -> None:
    """The PHI in query_text must NOT appear in the SQLite payload column."""
    await queue.enqueue(_event("99"))

    raw = sqlite3.connect(tmp_path / "fallback.db")
    try:
        rows = raw.execute("SELECT enqueued_at, payload FROM fallback_queue").fetchall()
    finally:
        raw.close()
    assert len(rows) == 1
    enqueued_at, payload = rows[0]

    assert isinstance(enqueued_at, str)  # plaintext for replay ordering
    assert isinstance(payload, bytes)
    assert b"phi-bearing query" not in payload, "payload column leaked plaintext PHI"


@pytest.mark.asyncio
async def test_sink_failure_preserves_row_and_increments_attempts(
    tmp_path: Path,
    queue: FallbackQueue,
) -> None:
    """If replay sink throws, the row stays for retry."""
    await queue.enqueue(_event("aa"))

    async def failing_sink(event: AuditEvent) -> None:
        raise RuntimeError("downstream still down")

    with pytest.raises(RuntimeError):
        await queue.replay(failing_sink)

    raw = sqlite3.connect(tmp_path / "fallback.db")
    try:
        row = raw.execute("SELECT replay_attempts FROM fallback_queue").fetchone()
    finally:
        raw.close()

    assert await queue.depth() == 1
    assert row is not None and row[0] == 1


@pytest.mark.asyncio
async def test_corrupted_ciphertext_is_dropped(
    tmp_path: Path,
    queue: FallbackQueue,
) -> None:
    """If a row's payload can't be decrypted (e.g. key rotation), drop it rather than block."""
    await queue.enqueue(_event("cc"))

    raw = sqlite3.connect(tmp_path / "fallback.db")
    try:
        raw.execute("UPDATE fallback_queue SET payload = ?", (b"not-fernet-ciphertext",))
        raw.commit()
    finally:
        raw.close()

    received: list[AuditEvent] = []

    async def sink(event: AuditEvent) -> None:
        received.append(event)

    replayed = await queue.replay(sink)
    assert replayed == 0
    assert received == []
    assert await queue.depth() == 0
