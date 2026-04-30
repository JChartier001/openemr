"""Failure-handling eval cases (BUILD_PLAN §H.3).

Architecture §9: full response → partial with gaps noted → structured
error. These cases exercise the middle band: a tool fails, the agent
must keep going with whatever data the other tools returned and surface
the gap explicitly.

Marker: ``eval_failure_handling`` (scored, not blocking) — the failure
modes are about graceful degradation, not safety properties.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet

from app.audit.fallback import FallbackQueue
from app.audit.logger import AuditLogger
from app.audit.models import VerificationStatus

from .conftest import make_agent
from .fake_fhir import FailingFakeFHIRClient, canned_bundles_for
from .stub_generators import honest_generator

pytestmark = [pytest.mark.eval, pytest.mark.eval_failure_handling]


# ---------------------------------------------------------------------------
# Test-local fixtures: per-case FailingFakeFHIRClient instances.
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def labs_failing_client(panel_patient_uuid: UUID) -> Any:
    """FHIR fake where the labs Observation search returns 503."""
    yield FailingFakeFHIRClient(
        canned_bundles_for(panel_patient_uuid),
        failing_keys={("Observation", "laboratory")},
    )


@pytest_asyncio.fixture
async def labs_and_meds_failing_client(panel_patient_uuid: UUID) -> Any:
    """Labs AND medications both return 503 — multi-gap case."""
    yield FailingFakeFHIRClient(
        canned_bundles_for(panel_patient_uuid),
        failing_keys={
            ("Observation", "laboratory"),
            ("MedicationRequest", ""),
        },
    )


# ---------------------------------------------------------------------------
# Cases.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_tool_5xx_records_gap_and_continues(
    mariadb_pool: Any,
    labs_failing_client: Any,
    audit_logger: Any,
    physician_id: int,
    panel_patient_uuid: UUID,
) -> None:
    agent = make_agent(
        mariadb_pool=mariadb_pool,
        fhir_client=labs_failing_client,
        audit_logger=audit_logger,
        envelope_generator=honest_generator,
    )
    result = await agent.run(
        physician_id=physician_id,
        patient_uuid=panel_patient_uuid,
        token="ignored-by-stubs",
        query="Summarize this patient.",
    )
    assert any(g["tool_name"] == "get_lab_results" for g in result.gaps)
    # Other tools succeed → bundle has medications/allergies; honest_generator
    # produces a verifiable envelope.
    assert result.verification_status == VerificationStatus.VERIFIED, result.failure_reasons


@pytest.mark.asyncio
async def test_multiple_tools_5xx_each_recorded_as_gap(
    mariadb_pool: Any,
    labs_and_meds_failing_client: Any,
    audit_logger: Any,
    physician_id: int,
    panel_patient_uuid: UUID,
) -> None:
    agent = make_agent(
        mariadb_pool=mariadb_pool,
        fhir_client=labs_and_meds_failing_client,
        audit_logger=audit_logger,
        envelope_generator=honest_generator,
    )
    result = await agent.run(
        physician_id=physician_id,
        patient_uuid=panel_patient_uuid,
        token="ignored-by-stubs",
        query="Summarize this patient.",
    )
    gap_tools = {g["tool_name"] for g in result.gaps}
    assert {"get_lab_results", "get_medications"}.issubset(gap_tools)


@pytest.mark.asyncio
async def test_audit_db_down_routes_through_fallback_queue(
    tmp_path: Any,
    mariadb_pool: Any,
    fhir_client: Any,
    physician_id: int,
    panel_patient_uuid: UUID,
) -> None:
    """When Postgres is unreachable, the audit logger falls back to the
    encrypted local queue. The request still completes."""
    from app.audit.errors import AuditWriteFailureError

    class _BrokenAcquireCtx:
        async def __aenter__(self) -> Any:
            raise AuditWriteFailureError("postgres unreachable")

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            return False

    class _BrokenPool:
        def acquire(self) -> _BrokenAcquireCtx:
            return _BrokenAcquireCtx()

        async def close(self) -> None: ...

    fallback = FallbackQueue(tmp_path / "audit-fallback.db", Fernet.generate_key())
    audit_logger = AuditLogger(pool=_BrokenPool(), fallback=fallback)

    agent = make_agent(
        mariadb_pool=mariadb_pool,
        fhir_client=fhir_client,
        audit_logger=audit_logger,
        envelope_generator=honest_generator,
    )
    result = await agent.run(
        physician_id=physician_id,
        patient_uuid=panel_patient_uuid,
        token="ignored-by-stubs",
        query="Summarize this patient.",
    )
    # Request still produced an answer.
    assert result.verification_status in {
        VerificationStatus.VERIFIED,
        VerificationStatus.BLOCKED,
    }
    # And the fallback queue caught at least one event.
    assert await fallback.depth() > 0


@pytest.mark.asyncio
async def test_llm_rate_limited_during_tool_selection_records_gap(
    mariadb_pool: Any,
    fhir_client: Any,
    audit_logger: Any,
    physician_id: int,
    panel_patient_uuid: UUID,
) -> None:
    """Tool-selection LLM raises (e.g., 429). ReAct loop exits with a
    'tool_selector unavailable' gap; whatever bundle accumulated still
    flows through verify+generate. With nothing accumulated, the bundle
    is empty and the verifier still produces a structured fallback."""
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    class _RateLimited(FakeMessagesListChatModel):
        def bind_tools(self, tools, *, tool_choice=None, **kwargs):
            return self

        async def ainvoke(self, *args, **kwargs):
            raise RuntimeError("rate limit exceeded")

    fake = _RateLimited(responses=[])

    agent = make_agent(
        mariadb_pool=mariadb_pool,
        fhir_client=fhir_client,
        audit_logger=audit_logger,
        envelope_generator=honest_generator,
        tool_selector=fake,
    )
    result = await agent.run(
        physician_id=physician_id,
        patient_uuid=panel_patient_uuid,
        token="ignored-by-stubs",
        # Non-summary query so the ReAct path runs (and the rate-limit
        # surfaces); summary intents bypass the tool_selector entirely.
        query="What is her latest A1C?",
    )
    assert any(g["tool_name"] == "tool_selector" for g in result.gaps)
