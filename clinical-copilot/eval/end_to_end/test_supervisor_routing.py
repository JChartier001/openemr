"""Week 2 supervisor routing smoke eval."""

from __future__ import annotations

import pytest

from app.agents.supervisor import route_request

pytestmark = [pytest.mark.eval, pytest.mark.eval_workflow]


def test_supervisor_routes_multimodal_evidence_question() -> None:
    decision = route_request(
        "For document_reference_id=doc-123 lab report, extract the A1C and cite guidelines"
    )

    assert decision.workers == ("chart-reader", "intake-extractor", "evidence-retriever")
    assert decision.document_reference_id == "doc-123"
    assert decision.doc_type == "lab_pdf"
