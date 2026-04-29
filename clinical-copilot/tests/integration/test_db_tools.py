"""Phase D integration tests for the two DB-backed tools.

get_appointments and get_patient_panel against the live MariaDB read-only user.
Verifies audit emission alongside the data result.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.auth.authorize import today_in_openemr_tz
from app.db.readonly import create_readonly_pool
from app.tools.appointments import get_appointments
from app.tools.patient_panel import get_patient_panel

pytestmark = pytest.mark.integration

PHYSICIAN_USER_ID = 6


def _dsn() -> str:
    return os.environ.get(
        "COPILOT_MARIADB_DSN",
        "mysql://copilot_readonly:copilot_dev_password@mysql:3306/openemr",
    )


def test_get_patient_panel_returns_seeded_panel() -> None:
    audit_logger = AsyncMock()

    async def _run() -> list[dict[str, object]]:
        pool = await create_readonly_pool(_dsn())
        try:
            entries = await get_patient_panel(
                physician_id=PHYSICIAN_USER_ID,
                pool=pool,
                audit_logger=audit_logger,
                request_id=uuid4(),
            )
        finally:
            pool.close()
            await pool.wait_closed()
        return [dict(e) for e in entries]

    panel = asyncio.run(_run())
    assert any(entry["pid"] == 2 for entry in panel)
    assert all(isinstance(entry["patient_uuid"], UUID) for entry in panel)
    audit_logger.log.assert_called_once()


def test_get_appointments_today_returns_zero_or_more() -> None:
    """Today rarely matches the seeded 2014 appointment dates, so the count is
    expected to be 0; the test confirms the query runs cleanly under the
    read-only grants and emits an audit event."""
    audit_logger = AsyncMock()

    async def _run() -> int:
        pool = await create_readonly_pool(_dsn())
        try:
            today = today_in_openemr_tz("UTC")
            assert isinstance(today, date)  # smoke check
            result = await get_appointments(
                physician_id=PHYSICIAN_USER_ID,
                pool=pool,
                audit_logger=audit_logger,
                request_id=uuid4(),
                openemr_tz="UTC",
            )
            return len(result)
        finally:
            pool.close()
            await pool.wait_closed()

    count = asyncio.run(_run())
    assert count >= 0
    audit_logger.log.assert_called_once()
    event = audit_logger.log.call_args.args[0]
    assert event.tool_name == "get_appointments"
    assert event.resource_count == count
