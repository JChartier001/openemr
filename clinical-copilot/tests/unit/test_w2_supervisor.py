"""Week 2 supervisor routing tests."""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.agents.graph import _call_supervisor_workers_fixed, supervisor_node
from app.agents.supervisor import route_request
from app.agents.tool_results import ToolResultLog
from app.audit.models import EventType

PATIENT = UUID("a1a5e99e-d878-44c4-af84-202852020ba4")


def test_route_request_detects_lab_document_and_guidelines() -> None:
    decision = route_request(
        "Extract lab report document_reference_id=doc-123 and cite diabetes guideline evidence"
    )

    assert decision.document_reference_id == "doc-123"
    assert decision.doc_type == "lab_pdf"
    assert decision.workers == ("chart-reader", "intake-extractor", "evidence-retriever")
    assert "guideline_evidence_requested" in decision.reason_codes


def test_route_request_treats_lipid_panel_as_lab_document() -> None:
    decision = route_request(
        "Based on the uploaded lipid panel and this patient's diabetes/HTN history, "
        "what guideline evidence is relevant?"
    )

    assert decision.doc_type == "lab_pdf"
    assert decision.workers == ("chart-reader", "intake-extractor", "evidence-retriever")


def test_route_request_detects_intake_document() -> None:
    decision = route_request("Use uploaded intake document doc/abc-999 for family history")

    assert decision.document_reference_id == "abc-999"
    assert decision.doc_type == "intake_form"
    assert decision.workers == ("chart-reader", "intake-extractor")


def test_route_request_uses_documents_for_pre_visit_brief() -> None:
    decision = route_request("Give me the pre-visit brief")

    assert decision.doc_type is None
    assert decision.workers == ("chart-reader", "intake-extractor")
    assert "summary_document_context_requested" in decision.reason_codes


@pytest.mark.asyncio
async def test_supervisor_node_logs_route_event() -> None:
    audit_logger = AsyncMock(log=AsyncMock())
    state = {
        "request_id": UUID("00000000-0000-0000-0000-000000000001"),
        "physician_id": 6,
        "patient_uuid": PATIENT,
        "query": "Find guideline evidence for A1C diagnosis criteria",
    }

    result = await supervisor_node(
        state,
        {"configurable": {"runtime": {"audit_logger": audit_logger}}},
    )

    event = audit_logger.log.call_args.args[0]
    assert event.event_type == EventType.SUPERVISOR_ROUTE
    assert event.tool_name == "supervisor"
    assert event.fhir_resource_ids == ("chart-reader", "evidence-retriever")
    assert result["supervisor_route"]["workers"] == ["chart-reader", "evidence-retriever"]


@pytest.mark.asyncio
async def test_fixed_supervisor_worker_runs_guideline_retrieval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_retrieve_guideline_evidence(**kwargs: object) -> list[dict[str, object]]:
        assert kwargs["query"] == "Find guideline evidence for A1C diagnosis criteria"
        return [{"chunk_id": "ada-2026-a1c-diagnosis"}]

    monkeypatch.setattr(
        "app.agents.graph.retrieve_guideline_evidence",
        fake_retrieve_guideline_evidence,
    )
    log = ToolResultLog(active_patient_uuid=PATIENT)
    gaps = []

    _, guideline_evidence = await _call_supervisor_workers_fixed(
        state={
            "request_id": UUID("00000000-0000-0000-0000-000000000001"),
            "physician_id": 6,
            "patient_uuid": PATIENT,
            "query": "Find guideline evidence for A1C diagnosis criteria",
            "supervisor_route": {
                "workers": ["intake-extractor", "evidence-retriever"],
                "document_reference_id": None,
            },
        },
        runtime={"audit_logger": AsyncMock(log=AsyncMock())},
        log=log,
        gaps=gaps,
    )

    assert guideline_evidence == [{"chunk_id": "ada-2026-a1c-diagnosis"}]
    assert gaps == []
    assert log.ids_for_tool("retrieve_guideline_evidence") == {"ada-2026-a1c-diagnosis"}


@pytest.mark.asyncio
async def test_fixed_supervisor_worker_selects_recent_lab_document_without_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_attach_and_extract(**kwargs: object) -> dict[str, object]:
        assert kwargs["document_reference_id"] == "doc-lab"
        assert kwargs["doc_type"] == "lab_pdf"
        return {
            "document_reference_id": "doc-lab",
            "doc_type": "lab_pdf",
            "payload": {"results": []},
        }

    monkeypatch.setattr("app.agents.graph.attach_and_extract", fake_attach_and_extract)
    log = ToolResultLog(active_patient_uuid=PATIENT)
    gaps = []

    document_extractions, _ = await _call_supervisor_workers_fixed(
        state={
            "request_id": UUID("00000000-0000-0000-0000-000000000002"),
            "physician_id": 6,
            "patient_uuid": PATIENT,
            "query": "Extract the uploaded lab report",
            "supervisor_route": {
                "workers": ["intake-extractor"],
                "document_reference_id": None,
                "doc_type": "lab_pdf",
            },
        },
        runtime={
            "pool": object(),
            "fhir_client": object(),
            "token": "openemr-session",
            "audit_logger": AsyncMock(log=AsyncMock()),
            "openemr_tz": "UTC",
            "extraction_pool": object(),
        },
        log=log,
        gaps=gaps,
        recent_documents=[
            {
                "id": "doc-lab",
                "document_id": 42,
                "title": "CBC lab report.pdf",
                "category": "Lab report",
                "mime_type": "application/pdf",
                "storage_type": "file",
                "document_date": "2026-05-05",
                "created_on": "2026-05-05",
                "encounter_id": None,
            }
        ],
    )

    assert document_extractions[0]["document_reference_id"] == "doc-lab"
    assert gaps == []
    assert log.ids_for_tool("attach_and_extract") == {"doc-lab"}


@pytest.mark.asyncio
async def test_fixed_supervisor_worker_extracts_intake_and_lab_for_pre_visit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    async def fake_attach_and_extract(**kwargs: object) -> dict[str, object]:
        document_reference_id = str(kwargs["document_reference_id"])
        doc_type = str(kwargs["doc_type"])
        calls.append((document_reference_id, doc_type))
        return {
            "document_reference_id": document_reference_id,
            "doc_type": doc_type,
            "payload": (
                {"chief_concern": "follow-up"}
                if doc_type == "intake_form"
                else {"results": []}
            ),
        }

    monkeypatch.setattr("app.agents.graph.attach_and_extract", fake_attach_and_extract)
    log = ToolResultLog(active_patient_uuid=PATIENT)
    gaps = []

    document_extractions, _ = await _call_supervisor_workers_fixed(
        state={
            "request_id": UUID("00000000-0000-0000-0000-000000000003"),
            "physician_id": 6,
            "patient_uuid": PATIENT,
            "query": "Give me the pre-visit brief",
            "supervisor_route": {
                "workers": ["chart-reader", "intake-extractor"],
                "document_reference_id": None,
                "doc_type": None,
            },
        },
        runtime={
            "pool": object(),
            "fhir_client": object(),
            "token": "openemr-session",
            "audit_logger": AsyncMock(log=AsyncMock()),
            "openemr_tz": "UTC",
            "extraction_pool": object(),
        },
        log=log,
        gaps=gaps,
        recent_documents=[
            {
                "id": "doc-lab",
                "document_id": 42,
                "title": "lipid lab report.pdf",
                "category": "Lab report",
                "mime_type": "application/pdf",
                "storage_type": "file",
                "document_date": "2026-05-05",
                "created_on": "2026-05-05",
                "encounter_id": None,
            },
            {
                "id": "doc-intake",
                "document_id": 43,
                "title": "new patient intake form.pdf",
                "category": "Patient Information",
                "mime_type": "application/pdf",
                "storage_type": "file",
                "document_date": "2026-05-05",
                "created_on": "2026-05-05",
                "encounter_id": None,
            },
        ],
    )

    assert calls == [("doc-intake", "intake_form"), ("doc-lab", "lab_pdf")]
    assert [item["document_reference_id"] for item in document_extractions] == [
        "doc-intake",
        "doc-lab",
    ]
    assert gaps == []
    assert log.ids_for_tool("attach_and_extract") == {"doc-intake", "doc-lab"}
