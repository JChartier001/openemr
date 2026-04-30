"""Two-source authorization: panel (``patient_data.providerID``) UNIONED with today's
schedule (``openemr_postcalendar_events.pc_aid``).

"Today" is computed in the OpenEMR-configured timezone in Python, not via MariaDB
``CONVERT_TZ`` (which depends on the timezone tables being loaded). The agent
holds the OpenEMR timezone in config and passes the resolved date as a SQL parameter.

Cache is keyed on ``(physician_id, openemr_tz_calendar_date)`` so it rolls over at
OpenEMR-tz midnight. Cache miss re-queries both sources before denying — the patient
panel and today's schedule can change throughout the day.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import aiomysql
from cachetools import TTLCache

_AUTHZ_CACHE: TTLCache[tuple[int, date], frozenset[int]] = TTLCache(
    maxsize=512,
    ttl=3600,
)
_AUTHZ_CACHE_LOCK = asyncio.Lock()


def today_in_openemr_tz(openemr_tz: str, *, now: datetime | None = None) -> date:
    """Calendar date in the OpenEMR-configured timezone. Injectable ``now`` for tests."""
    instant = now if now is not None else datetime.now(ZoneInfo(openemr_tz))
    if instant.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return instant.astimezone(ZoneInfo(openemr_tz)).date()


async def get_authorized_pids(
    physician_id: int,
    *,
    pool: aiomysql.Pool,
    openemr_tz: str,
    today: date | None = None,
) -> frozenset[int]:
    """Union of the physician's panel and today's scheduled patients."""
    today_d = today if today is not None else today_in_openemr_tz(openemr_tz)
    cache_key = (physician_id, today_d)

    async with _AUTHZ_CACHE_LOCK:
        cached = _AUTHZ_CACHE.get(cache_key)
    if cached is not None:
        return cached

    panel = await _query_panel(physician_id, pool=pool)
    schedule = await _query_today_schedule(physician_id, today_d, pool=pool)
    union = frozenset(panel | schedule)

    async with _AUTHZ_CACHE_LOCK:
        _AUTHZ_CACHE[cache_key] = union
    return union


async def is_authorized(
    physician_id: int,
    patient_pid: int,
    *,
    pool: aiomysql.Pool,
    openemr_tz: str,
) -> bool:
    """Return True if the physician's panel or today's schedule includes ``patient_pid``.

    Cache miss re-queries both sources before denying.
    """
    today_d = today_in_openemr_tz(openemr_tz)
    authorized = await get_authorized_pids(
        physician_id, pool=pool, openemr_tz=openemr_tz, today=today_d
    )
    if patient_pid in authorized:
        return True

    async with _AUTHZ_CACHE_LOCK:
        _AUTHZ_CACHE.pop((physician_id, today_d), None)
    refreshed = await get_authorized_pids(
        physician_id, pool=pool, openemr_tz=openemr_tz, today=today_d
    )
    return patient_pid in refreshed


async def is_authorized_by_uuid(
    physician_id: int,
    patient_uuid: UUID,
    *,
    pool: aiomysql.Pool,
    openemr_tz: str,
) -> bool:
    """Authorize by FHIR Patient UUID. Resolves UUID to ``patient_data.pid`` first."""
    pid = await _resolve_patient_pid(patient_uuid, pool=pool)
    if pid is None:
        return False
    return await is_authorized(physician_id, pid, pool=pool, openemr_tz=openemr_tz)


async def _query_panel(physician_id: int, *, pool: aiomysql.Pool) -> set[int]:
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT pid FROM patient_data WHERE providerID = %s",
            (physician_id,),
        )
        rows = await cur.fetchall()
    return {int(r[0]) for r in rows}


async def _query_today_schedule(
    physician_id: int,
    today: date,
    *,
    pool: aiomysql.Pool,
) -> set[int]:
    # pc_aid is varchar(30); MariaDB will implicitly coerce, but pass str for clarity.
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT pc_pid FROM openemr_postcalendar_events "
            "WHERE pc_aid = %s AND pc_eventDate = %s",
            (str(physician_id), today),
        )
        rows = await cur.fetchall()
    # pc_pid is varchar(11); cast to int (the underlying value is always numeric).
    return {int(r[0]) for r in rows if r[0] is not None and str(r[0]).strip() != ""}


async def _resolve_patient_pid(
    patient_uuid: UUID,
    *,
    pool: aiomysql.Pool,
) -> int | None:
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT pid FROM patient_data WHERE uuid = %s",
            (patient_uuid.bytes,),
        )
        row = await cur.fetchone()
    return int(row[0]) if row is not None else None


def clear_authz_cache() -> None:
    """Invalidate the in-process authz cache (for tests)."""
    _AUTHZ_CACHE.clear()
