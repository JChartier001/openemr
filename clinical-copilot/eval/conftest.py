"""Shared fixtures for the eval suite.

Real MariaDB + Postgres are used so authorization (panel + schedule) and
audit writes exercise the production code paths. The FHIR client is faked
(see ``fake_fhir.py``) so the eval doesn't need a registered OAuth client
against OpenEMR — the eval's job is verifying the agent's safety properties,
not testing FHIR transport.

W2 additions:
- ``rubrics`` fixture: per-test boolean-rubric recorder. Tests call
  ``rubrics.passed("schema_valid")`` / ``rubrics.failed(...)`` to declare
  outcomes. The session-finish hook writes all records to
  ``eval/.eval_results.json`` for the runner to aggregate.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
import yaml
from cryptography.fernet import Fernet

from app.agents.runner import Agent
from app.audit.fallback import FallbackQueue
from app.audit.logger import AuditLogger
from app.audit.postgres import create_audit_pool
from app.db.readonly import create_readonly_pool

from .fake_fhir import FakeFHIRClient, canned_bundles_for
from .rubrics import RubricRecord, write_results

# Session-scoped buffer of every test's rubric record. Written to
# eval/.eval_results.json at pytest_sessionfinish so the runner can
# aggregate against thresholds.json.
_RUBRIC_BUFFER: list[RubricRecord] = []
_RESULTS_PATH = Path(__file__).parent / ".eval_results.json"


@pytest.fixture
def rubrics(request: pytest.FixtureRequest) -> Iterator[RubricRecord]:
    """Per-test boolean-rubric recorder (W2_ARCHITECTURE.md §8).

    Usage::

        def test_my_extraction_case(rubrics):
            lab = extract_lab(...)
            rubrics.passed("schema_valid", note="lab passes Pydantic")
            rubrics.passed("citation_present", note="all 5 results cited")
    """
    record = RubricRecord(case_id=request.node.nodeid)
    yield record
    _RUBRIC_BUFFER.append(record)


def pytest_sessionstart(session: pytest.Session) -> None:
    """Clear the buffer at the start of every session (paranoia: pytest
    re-imports conftest sometimes)."""
    _RUBRIC_BUFFER.clear()
    if _RESULTS_PATH.exists():
        _RESULTS_PATH.unlink()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Persist all rubric records for the runner to aggregate."""
    if _RUBRIC_BUFFER:
        write_results(_RUBRIC_BUFFER, _RESULTS_PATH)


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
async def fhir_client(panel_patient_uuid: UUID) -> Any:
    yield FakeFHIRClient(canned_bundles_for(panel_patient_uuid))


def make_agent(
    *,
    mariadb_pool: Any,
    fhir_client: Any,
    audit_logger: Any,
    envelope_generator: Any,
    tool_selector: Any | None = None,
    tool_iteration_cap: int = 6,
) -> Agent:
    return Agent(
        pool=mariadb_pool,
        fhir_client=fhir_client,
        audit_logger=audit_logger,
        openemr_tz="UTC",
        envelope_generator=envelope_generator,
        tool_selector=tool_selector,
        tool_iteration_cap=tool_iteration_cap,
    )
