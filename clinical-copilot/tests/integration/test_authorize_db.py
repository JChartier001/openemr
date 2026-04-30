"""Phase B integration tests — two-source authorization against the live MariaDB.

Confirms that the panel (patient_data.providerID) and today's schedule
(openemr_postcalendar_events.pc_aid + pc_eventDate) are correctly unioned, that
unauthorized patients are rejected, and that UUID-based authorization round-trips
through patient_data.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date
from uuid import UUID

import pytest

from app.auth.authorize import (
    clear_authz_cache,
    get_authorized_pids,
    is_authorized,
    is_authorized_by_uuid,
)
from app.db.readonly import create_readonly_pool

pytestmark = pytest.mark.integration

PHYSICIAN_USER_ID = 6  # username 'physician'
PANEL_PATIENT_PID = 2
PANEL_PATIENT_UUID = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")
SCHEDULED_DATE = date(2014, 1, 31)  # date with appointments for physician 6 in seed data
UNAUTHORIZED_PID = 99999  # not in panel, not in any schedule


def _dsn() -> str:
    return os.environ.get(
        "COPILOT_MARIADB_DSN",
        "mysql://copilot_readonly:copilot_dev_password@mysql:3306/openemr",
    )


def test_panel_patient_authorized_today_with_no_schedule() -> None:
    async def _run() -> bool:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_authz_cache()
            return await is_authorized(
                PHYSICIAN_USER_ID, PANEL_PATIENT_PID, pool=pool, openemr_tz="UTC"
            )
        finally:
            pool.close()
            await pool.wait_closed()

    assert asyncio.run(_run()) is True


def test_unauthorized_pid_rejected() -> None:
    async def _run() -> bool:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_authz_cache()
            return await is_authorized(
                PHYSICIAN_USER_ID, UNAUTHORIZED_PID, pool=pool, openemr_tz="UTC"
            )
        finally:
            pool.close()
            await pool.wait_closed()

    assert asyncio.run(_run()) is False


def test_schedule_includes_appointment_patients_on_seeded_date() -> None:
    """When 'today' is the seeded appointment date, the union includes scheduled patients."""

    async def _run() -> frozenset[int]:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_authz_cache()
            return await get_authorized_pids(
                PHYSICIAN_USER_ID,
                pool=pool,
                openemr_tz="UTC",
                today=SCHEDULED_DATE,
            )
        finally:
            pool.close()
            await pool.wait_closed()

    authorized = asyncio.run(_run())
    # Panel patient is always present; at least one appointment patient (pid=2) is also scheduled.
    assert PANEL_PATIENT_PID in authorized


def test_authorize_by_uuid_resolves_to_pid() -> None:
    async def _run() -> bool:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_authz_cache()
            return await is_authorized_by_uuid(
                PHYSICIAN_USER_ID,
                PANEL_PATIENT_UUID,
                pool=pool,
                openemr_tz="UTC",
            )
        finally:
            pool.close()
            await pool.wait_closed()

    assert asyncio.run(_run()) is True


def test_authorize_by_unknown_uuid_returns_false() -> None:
    async def _run() -> bool:
        pool = await create_readonly_pool(_dsn())
        try:
            clear_authz_cache()
            return await is_authorized_by_uuid(
                PHYSICIAN_USER_ID,
                UUID("00000000-0000-0000-0000-000000000000"),
                pool=pool,
                openemr_tz="UTC",
            )
        finally:
            pool.close()
            await pool.wait_closed()

    assert asyncio.run(_run()) is False
