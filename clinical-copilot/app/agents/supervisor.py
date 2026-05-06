"""Deterministic supervisor routing for Week 2 agent workers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

WorkerName = Literal["chart-reader", "intake-extractor", "evidence-retriever"]


@dataclass(frozen=True, slots=True)
class SupervisorDecision:
    workers: tuple[WorkerName, ...]
    reason_codes: tuple[str, ...]
    document_reference_id: str | None = None
    doc_type: Literal["lab_pdf", "intake_form"] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "workers": list(self.workers),
            "reason_codes": list(self.reason_codes),
            "document_reference_id": self.document_reference_id,
            "doc_type": self.doc_type,
        }


_DOCUMENT_ID_RE = re.compile(
    r"\b(?:document_reference_id|documentreference|document|doc)[\s:=#/]+"
    r"([A-Za-z0-9][A-Za-z0-9._:-]{2,})\b",
    re.IGNORECASE,
)
_DOCUMENT_PATH_RE = re.compile(
    r"\b(?:documentreference|document|doc)/([A-Za-z0-9][A-Za-z0-9._:-]{2,})\b",
    re.IGNORECASE,
)
_GUIDELINE_RE = re.compile(
    r"\b(guidelines?|evidence|recommendation|criteria|screening|diagnos(?:is|tic)|"
    r"uspstf|ada|acc|aha|jnc)\b",
    re.IGNORECASE,
)
_DOCUMENT_RE = re.compile(
    r"\b(uploaded|document|docref|documentreference|binary|scan|scanned|pdf|image|"
    r"intake|form|lab report|outside record|attachment|extract)\b",
    re.IGNORECASE,
)
_SUMMARY_RE = re.compile(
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
_INTAKE_RE = re.compile(r"\b(intake|chief concern|family history|allerg(?:y|ies)|meds?)\b")
_LAB_REPORT_RE = re.compile(
    r"\b(lab report|lipid panel|lipids?|a1c|glucose|cholesterol|hdl|ldl|triglyceride)\b"
)


def route_request(query: str) -> SupervisorDecision:
    lowered = query.lower()
    workers: list[WorkerName] = []
    reasons: list[str] = []

    document_reference_id = _document_reference_id(query)
    doc_type = _doc_type(lowered)

    summary_context_requested = _SUMMARY_RE.search(query) is not None
    if _DOCUMENT_RE.search(query) or document_reference_id is not None or summary_context_requested:
        workers.append("intake-extractor")
        reasons.append(
            "summary_document_context_requested"
            if summary_context_requested
            else "document_context_requested"
        )
        if document_reference_id is not None:
            reasons.append("document_reference_id_present")
        if doc_type is not None:
            reasons.append(f"doc_type:{doc_type}")

    if _GUIDELINE_RE.search(query):
        workers.append("evidence-retriever")
        reasons.append("guideline_evidence_requested")

    if not workers or _needs_chart_context(query) or summary_context_requested:
        workers.insert(0, "chart-reader")
        reasons.append("chart_context_requested")

    return SupervisorDecision(
        workers=tuple(dict.fromkeys(workers)),
        reason_codes=tuple(dict.fromkeys(reasons)),
        document_reference_id=document_reference_id,
        doc_type=doc_type,
    )


def _document_reference_id(query: str) -> str | None:
    match = _DOCUMENT_PATH_RE.search(query) or _DOCUMENT_ID_RE.search(query)
    return match.group(1) if match else None


def _doc_type(lowered_query: str) -> Literal["lab_pdf", "intake_form"] | None:
    if _INTAKE_RE.search(lowered_query):
        return "intake_form"
    if _LAB_REPORT_RE.search(lowered_query):
        return "lab_pdf"
    return None


def _needs_chart_context(query: str) -> bool:
    return bool(
        re.search(
            r"\b(patient|chart|medication|medications|allerg(?:y|ies)|lab|labs|vital|"
            r"diagnos(?:is|es)|condition|summary|history|a1c|blood pressure)\b",
            query,
            re.IGNORECASE,
        )
    )
