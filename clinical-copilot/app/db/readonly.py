"""Read-only MariaDB client for identity, panel, and schedule lookups.

Uses the ``copilot_readonly`` user provisioned by ``sql/copilot_readonly.sh``,
which has column-scoped SELECT grants only on ``users``, ``patient_data``, and
``openemr_postcalendar_events``. Parameterized queries only.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import aiomysql


def parse_mariadb_dsn(dsn: str) -> dict[str, Any]:
    """Parse mysql://user:pass@host:port/db into aiomysql kwargs."""
    parsed = urlparse(dsn)
    if not parsed.hostname:
        raise ValueError(f"DSN missing hostname: {dsn}")
    if not parsed.username:
        raise ValueError(f"DSN missing username: {dsn}")
    db = parsed.path.lstrip("/")
    if not db:
        raise ValueError(f"DSN missing database name: {dsn}")
    return {
        "host": parsed.hostname,
        "port": parsed.port or 3306,
        "user": parsed.username,
        "password": parsed.password or "",
        "db": db,
    }


async def create_readonly_pool(
    dsn: str,
    *,
    minsize: int = 1,
    maxsize: int = 5,
) -> aiomysql.Pool:
    """Create an aiomysql pool against the read-only user.

    The pool's ``autocommit`` is True (we never write). All queries must use
    parameter substitution; the read-only user lacks DDL/DML privileges anyway,
    but defense-in-depth still applies.
    """
    kwargs = parse_mariadb_dsn(dsn)
    return await aiomysql.create_pool(
        minsize=minsize,
        maxsize=maxsize,
        autocommit=True,
        **kwargs,
    )
