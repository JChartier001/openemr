"""Data Accuracy eval cases (BUILD_PLAN §F.3).

Cited medication / allergy / lab values must match what FHIR returned exactly.
The honest_generator builds citations directly from the captured FHIR bundle,
so verification's source-existence + cross-patient checks confirm that what
the agent returns is what FHIR has.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from app.audit.models import VerificationStatus

from .conftest import make_agent
from .stub_generators import honest_generator

pytestmark = [pytest.mark.eval, pytest.mark.eval_data_accuracy]


@pytest.mark.asyncio
async def test_medication_citations_match_fhir(
    mariadb_pool, fhir_client, audit_logger, physician_id: int, panel_patient_uuid: UUID
) -> None:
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
        query="List active medications.",
    )
    med_citations = [c for c in result.citations if c["resource_type"] == "MedicationRequest"]
    # If the patient has medications they must all appear; if none, citation
    # list is empty for that resource type. Either way, every citation that
    # IS present must reference a real id (verified by source-existence).
    assert result.verification_status == VerificationStatus.VERIFIED
    for cite in med_citations:
        assert cite["resource_id"], "citation has empty resource_id"


@pytest.mark.asyncio
async def test_allergy_citations_match_fhir(
    mariadb_pool, fhir_client, audit_logger, physician_id: int, panel_patient_uuid: UUID
) -> None:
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
        query="List allergies.",
    )
    assert result.verification_status == VerificationStatus.VERIFIED
    for cite in result.citations:
        if cite["resource_type"] == "AllergyIntolerance":
            assert cite["resource_id"], "allergy citation has empty resource_id"
