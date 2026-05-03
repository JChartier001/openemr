"""Phase A integration smoke tests.

Run from inside the `clinical-copilot` container (where service hostnames resolve)
or from the host with the COPILOT_* env-var overrides set to point at forwarded ports.
"""

from __future__ import annotations

import asyncio
import os

import aiomysql
import asyncpg
import httpx
import pytest

pytestmark = pytest.mark.integration


def _agent_url() -> str:
    return os.environ.get("COPILOT_HEALTH_URL", "http://clinical-copilot:8000/health")


def _postgres_dsn() -> str:
    return os.environ.get(
        "COPILOT_POSTGRES_DSN",
        "postgres://copilot:copilot_dev_password@postgres:5432/copilot_audit",
    )


def _mariadb_host() -> str:
    return os.environ.get("COPILOT_MARIADB_HOST", "mysql")


def _mariadb_port() -> int:
    return int(os.environ.get("COPILOT_MARIADB_PORT", "3306"))


def _copilot_db_password() -> str:
    return os.environ.get("COPILOT_DB_PASSWORD", "copilot_dev_password")


def test_agent_health_in_compose() -> None:
    response = httpx.get(_agent_url(), timeout=5)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"


def test_postgres_audit_schema_initialized() -> None:
    async def _check() -> bool:
        conn = await asyncpg.connect(_postgres_dsn())
        try:
            return bool(
                await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
                    "WHERE table_name = 'audit_events')"
                )
            )
        finally:
            await conn.close()

    assert asyncio.run(_check()), "audit_events table missing — sql/audit_init.sql did not run"


def test_copilot_readonly_user_provisioned() -> None:
    """copilot-db-init created the read-only user with field-limited grants."""

    async def _check() -> tuple[bool, bool]:
        conn = await aiomysql.connect(
            host=_mariadb_host(),
            port=_mariadb_port(),
            user="copilot_readonly",
            password=_copilot_db_password(),
            db="openemr",
        )
        try:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id FROM users LIMIT 1")
                granted_select = True

                await cur.execute(
                    "SELECT pr.procedure_result_id "
                    "FROM procedure_result AS pr "
                    "JOIN procedure_report AS rpt "
                    "ON rpt.procedure_report_id = pr.procedure_report_id "
                    "JOIN procedure_order AS po "
                    "ON po.procedure_order_id = rpt.procedure_order_id "
                    "LEFT JOIN procedure_order_code AS poc "
                    "ON poc.procedure_order_id = po.procedure_order_id "
                    "LIMIT 1"
                )
                granted_lab_select = True

                await cur.execute(
                    "SELECT d.id "
                    "FROM documents AS d "
                    "LEFT JOIN categories_to_documents AS ctd "
                    "ON ctd.document_id = d.id "
                    "LEFT JOIN categories AS c "
                    "ON c.id = ctd.category_id "
                    "LIMIT 1"
                )
                granted_document_select = True

                try:
                    await cur.execute("SELECT password FROM users LIMIT 1")
                    leaked_password_column = True
                except Exception:
                    leaked_password_column = False
            return (
                granted_select and granted_lab_select and granted_document_select,
                leaked_password_column,
            )
        finally:
            conn.close()

    granted, leaked = asyncio.run(_check())
    assert granted, "copilot_readonly missing expected field-limited SELECT grants"
    assert not leaked, "copilot_readonly must NOT have access to users.password"
