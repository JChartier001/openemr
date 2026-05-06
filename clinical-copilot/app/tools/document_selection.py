"""Selection helpers for OpenEMR document extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.tools.documents import DocumentEntry

DocType = Literal["lab_pdf", "intake_form"]

_SUPPORTED_MIME_TYPES = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/tiff",
        "image/tif",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)
_SUPPORTED_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".docx")
_LAB_KEYWORDS = (
    "lab",
    "laboratory",
    "result",
    "results",
    "cbc",
    "cmp",
    "a1c",
    "hba1c",
    "glucose",
    "lipid",
    "cholesterol",
)
_INTAKE_KEYWORDS = (
    "intake",
    "form",
    "questionnaire",
    "history",
    "new patient",
    "patient information",
    "patient info",
    "registration",
)
_DOCUMENT_CONTEXT_RE = re.compile(
    r"\b(uploaded|document|docref|documentreference|binary|scan|scanned|pdf|image|"
    r"intake|form|lab report|lipid panel|outside record|attachment|extract)\b",
    re.IGNORECASE,
)
_SUMMARY_CONTEXT_RE = re.compile(
    r"\b(?:"
    r"pre[-\s]?visit(?:\s+(?:summary|brief))?"
    r"|visit prep"
    r"|prepare for (?:the )?visit"
    r"|summari[sz]e\s+(?:this\s+)?patient"
    r"|(?:show|give)\s+me\s+(?:a\s+)?(?:pre[-\s]?visit\s+)?(?:summary|brief)"
    r"|patient overview"
    r"|chart summary"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class DocumentExtractionSelection:
    document: DocumentEntry
    doc_type: DocType


def select_recent_document_for_extraction(
    documents: list[DocumentEntry],
    doc_type: DocType | None,
) -> DocumentEntry | None:
    """Pick the best recent supported document for a requested clinical schema.

    ``get_recent_documents`` already returns newest first, so this prefers the
    first supported document whose title/category matches the requested schema.
    If no title/category match exists, it falls back to the newest supported
    document. That keeps the MVP chat flow usable after a clinician uploads a
    single fresh report without forcing them to copy a FHIR id.
    """
    if doc_type is None:
        return None

    supported = [document for document in documents if _is_supported(document)]
    if not supported:
        return None

    keywords = _LAB_KEYWORDS if doc_type == "lab_pdf" else _INTAKE_KEYWORDS
    for document in supported:
        if _matches_keywords(document, keywords):
            return document
    return supported[0]


def select_document_extraction_for_query(
    *,
    query: str,
    documents: list[DocumentEntry],
    route_doc_type: DocType | None = None,
) -> DocumentExtractionSelection | None:
    """Select a document + schema when chat should extract recent uploads."""
    selections = select_document_extractions_for_query(
        query=query,
        documents=documents,
        route_doc_type=route_doc_type,
    )
    return selections[0] if selections else None


def select_document_extractions_for_query(
    *,
    query: str,
    documents: list[DocumentEntry],
    route_doc_type: DocType | None = None,
) -> list[DocumentExtractionSelection]:
    """Select document extractions for a chat request.

    Narrow document questions extract one schema-specific document. Pre-visit
    summary requests gather both clinical schemas when the patient has recent
    supported uploads, so an intake form and a lab report can both contribute.
    """
    if route_doc_type is not None:
        selected = select_recent_document_for_extraction(documents, route_doc_type)
        if selected is None:
            return []
        return [DocumentExtractionSelection(document=selected, doc_type=route_doc_type)]

    if not (_DOCUMENT_CONTEXT_RE.search(query) or _SUMMARY_CONTEXT_RE.search(query)):
        return []

    if _SUMMARY_CONTEXT_RE.search(query):
        selections: list[DocumentExtractionSelection] = []
        seen_ids: set[str] = set()
        for doc_type in ("intake_form", "lab_pdf"):
            selected = select_recent_document_for_extraction(documents, doc_type)
            if selected is None:
                continue
            document_id = str(selected.get("id") or "")
            if document_id in seen_ids:
                continue
            seen_ids.add(document_id)
            selections.append(DocumentExtractionSelection(document=selected, doc_type=doc_type))
        if selections:
            return selections

    for document in documents:
        inferred = infer_doc_type_from_document(document)
        if inferred is not None and _is_supported(document):
            return [DocumentExtractionSelection(document=document, doc_type=inferred)]
    return []


def infer_doc_type_from_document(document: DocumentEntry) -> DocType | None:
    if _matches_keywords(document, _LAB_KEYWORDS):
        return "lab_pdf"
    if _matches_keywords(document, _INTAKE_KEYWORDS):
        return "intake_form"
    return None


def _is_supported(document: DocumentEntry) -> bool:
    if not document.get("id"):
        return False
    mime_type = str(document.get("mime_type") or "").lower().strip()
    if mime_type in _SUPPORTED_MIME_TYPES or mime_type.startswith("image/"):
        return True
    title = str(document.get("title") or "").lower().strip()
    return title.endswith(_SUPPORTED_EXTENSIONS)


def _matches_keywords(document: DocumentEntry, keywords: tuple[str, ...]) -> bool:
    haystack = " ".join(
        str(document.get(key) or "").lower()
        for key in ("title", "category", "mime_type")
    )
    return any(keyword in haystack for keyword in keywords)
