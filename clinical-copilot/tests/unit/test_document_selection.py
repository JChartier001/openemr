"""Document extraction selection tests."""

from __future__ import annotations

from app.tools.document_selection import select_document_extractions_for_query
from app.tools.documents import DocumentEntry


def _document(
    *,
    document_id: str,
    title: str,
    category: str,
) -> DocumentEntry:
    return {
        "id": document_id,
        "document_id": 1,
        "title": title,
        "category": category,
        "mime_type": "application/pdf",
        "storage_type": "file_url",
        "document_date": "2026-05-05",
        "created_on": "2026-05-05",
        "encounter_id": None,
    }


def test_pre_visit_summary_selects_intake_and_lab_documents() -> None:
    documents = [
        _document(document_id="doc-lab", title="lipid lab report.pdf", category="Lab Report"),
        _document(
            document_id="doc-intake",
            title="new patient intake form.pdf",
            category="Patient Information",
        ),
    ]

    selections = select_document_extractions_for_query(
        query="Give me the pre-visit brief",
        documents=documents,
    )

    assert [(item.document["id"], item.doc_type) for item in selections] == [
        ("doc-intake", "intake_form"),
        ("doc-lab", "lab_pdf"),
    ]


def test_specific_lab_question_selects_only_lab_document() -> None:
    documents = [
        _document(
            document_id="doc-intake",
            title="new patient intake form.pdf",
            category="Patient Information",
        ),
        _document(document_id="doc-lab", title="lipid lab report.pdf", category="Lab Report"),
    ]

    selections = select_document_extractions_for_query(
        query="What does the latest lab report say?",
        documents=documents,
        route_doc_type="lab_pdf",
    )

    assert [(item.document["id"], item.doc_type) for item in selections] == [
        ("doc-lab", "lab_pdf"),
    ]


def test_lipid_panel_followup_selects_lab_document() -> None:
    documents = [
        _document(
            document_id="doc-intake",
            title="new patient intake form.pdf",
            category="Patient Information",
        ),
        _document(document_id="doc-lab", title="lipid lab report.pdf", category="Lab Report"),
    ]

    selections = select_document_extractions_for_query(
        query="Based on the uploaded lipid panel, what do guidelines say?",
        documents=documents,
        route_doc_type="lab_pdf",
    )

    assert [(item.document["id"], item.doc_type) for item in selections] == [
        ("doc-lab", "lab_pdf"),
    ]


def test_patient_information_category_can_select_intake_form() -> None:
    documents = [
        _document(
            document_id="doc-intake",
            title="uploaded-document.pdf",
            category="Patient Information",
        ),
    ]

    selections = select_document_extractions_for_query(
        query="Give me the pre-visit brief",
        documents=documents,
    )

    assert [(item.document["id"], item.doc_type) for item in selections] == [
        ("doc-intake", "intake_form"),
    ]
