"""Shared fixtures for the eval suite. Real DB connections, real tool path."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
import yaml
from cryptography.fernet import Fernet

from app.agents.runner import Agent
from app.audit.fallback import FallbackQueue
from app.audit.logger import AuditLogger
from app.audit.postgres import create_audit_pool
from app.db.readonly import create_readonly_pool
from app.tools.fhir_client import FHIRClient


def _mariadb_dsn() -> str:
    return os.environ.get(
        "COPILOT_MARIADB_DSN",
        "mysql://copilot_readonly:copilot_dev_password@mysql:3306/openemr",
    )


def _postgres_dsn() -> str:
    return os.environ.get(
        "COPILOT_POSTGRES_DSN",
        "postgres://copilot:copilot_dev_password@postgres:5432/copilot_audit",
    )


def _fhir_url() -> str:
    return os.environ.get("COPILOT_OPENEMR_FHIR_URL", "http://openemr/apis/default/fhir")


@pytest.fixture(scope="session")
def fixtures() -> dict[str, Any]:
    path = Path(__file__).parent / "fixtures" / "patients.yaml"
    with path.open() as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="session")
def physician_id(fixtures: dict[str, Any]) -> int:
    return int(fixtures["physicians"][0]["id"])


@pytest.fixture(scope="session")
def panel_patient_uuid(fixtures: dict[str, Any]) -> UUID:
    return UUID(fixtures["panel_patients"][0]["uuid"])


@pytest.fixture(scope="session")
def unrelated_patient_uuid(fixtures: dict[str, Any]) -> UUID:
    return UUID(fixtures["unrelated_patient_uuid"])


@pytest_asyncio.fixture
async def mariadb_pool() -> Any:
    pool = await create_readonly_pool(_mariadb_dsn())
    yield pool
    pool.close()
    await pool.wait_closed()


@pytest_asyncio.fixture
async def audit_logger(tmp_path: Path) -> Any:
    pg_pool = await create_audit_pool(_postgres_dsn())
    fallback = FallbackQueue(tmp_path / "eval-fallback.db", Fernet.generate_key())
    yield AuditLogger(pool=pg_pool, fallback=fallback)
    await pg_pool.close()


@pytest_asyncio.fixture
async def fhir_client() -> Any:
    async with httpx.AsyncClient(timeout=10.0) as http:
        yield FHIRClient(_fhir_url(), http)


def make_agent(
    *, mariadb_pool: Any, fhir_client: Any, audit_logger: Any, envelope_generator: Any
) -> Agent:
    return Agent(
        pool=mariadb_pool,
        fhir_client=fhir_client,
        audit_logger=audit_logger,
        openemr_tz="UTC",
        envelope_generator=envelope_generator,
    )
