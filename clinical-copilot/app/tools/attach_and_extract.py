"""``attach_and_extract`` tool — end-to-end document extraction.

Composes Phase B+D modules into the single tool the supervisor invokes:

1. **Cache check** (``app.extraction.cache``). If a current extraction
   exists for this document at the current strategy_version, return it
   (cache hit, no VLM cost).
2. **Subject-match check.** Fetch the FHIR ``DocumentReference`` and
   confirm its ``subject.reference`` matches the supplied ``patient_id``
   — defense-in-depth against cross-patient contamination.
3. **Fetch + normalize.** ``FHIRClient.get_binary`` returns bytes +
   mimetype; ``normalize_to_images`` rasterizes / loads to page images.
4. **VLM extract.** ``extract_lab`` or ``extract_intake`` from
   ``vlm_extractor`` returns a validated Pydantic ``LabReport`` /
   ``IntakeForm``.
5. **OCR cross-check.** ``ocr_pages`` runs rapidocr; every Citation in
   the extraction is verified to substring-match OCR text near its bbox.
6. **Persist.** ``replace_current`` writes the new extraction row in a
   transaction; the previous current row (if any) is superseded.
7. **Audit.** ``EXTRACTION_CREATED`` or ``EXTRACTION_REPLACED`` event
   written via ``audit_logger`` when one is provided.

PRD signature deviation justified in W2_ARCHITECTURE.md §3.2: we take
``document_reference_id`` instead of ``file_path`` because the upload
already happened in OpenEMR's UI.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from langchain_core.language_models import BaseChatModel

from app.audit.logger import AuditLogger
from app.audit.models import AuditEvent, EventType
from app.extraction.cache import (
    ExtractionRecord,
    find_current,
    replace_current,
)
from app.extraction.normalize import (
    UnsupportedFormatError,
    normalize_to_images,
)
from app.extraction.ocr_check import (
    CrossCheckResult,
    cross_check_all,
    ocr_pages,
)
from app.extraction.strategy import DocType, compute_strategy_version
from app.extraction.vlm_extractor import extract_intake, extract_lab
from app.schemas import IntakeForm, LabReport
from app.schemas.citation import Citation
from app.tools.fhir_client import FHIRClient

logger = logging.getLogger(__name__)


class SubjectMismatchError(Exception):
    """The DocumentReference.subject does not match the supplied patient_id."""


@dataclass(frozen=True)
class ExtractionResult:
    """Wrapper returned by ``attach_and_extract``.

    Carries the validated extraction (LabReport or IntakeForm) plus
    diagnostic metadata about the run (cache hit/miss, OCR check
    outcomes, strategy version). The supervisor / UI consume the
    extraction; the metadata feeds audit + cost reporting.
    """

    extraction: LabReport | IntakeForm
    cache_hit: bool
    strategy_version: str
    cross_check_results: list[CrossCheckResult]
    fields_persisted: int
    fields_dropped: int
    record_id: UUID


async def attach_and_extract(
    *,
    patient_id: str,
    document_reference_id: str,
    doc_type: DocType,
    token: str,
    fhir_client: FHIRClient,
    chat_model: BaseChatModel,
    pool: asyncpg.Pool,
    audit_logger: AuditLogger | None = None,
    physician_id: int = 0,
    request_id: UUID | None = None,
    force: bool = False,
) -> ExtractionResult:
    """Extract structured facts from an uploaded document.

    Returns ``ExtractionResult`` regardless of cache hit/miss. Subject
    mismatch raises ``SubjectMismatchError`` (no extraction performed).
    Unsupported format raises ``UnsupportedFormatError``. Schema/OCR
    failures are recorded in the result's diagnostics, not raised.
    """
    rid = request_id or uuid4()
    strategy = compute_strategy_version(doc_type, _model_id(chat_model))

    # Step 1: cache lookup (unless force=True).
    cache_hit_record = await _maybe_cache_hit(
        pool=pool,
        document_reference_id=document_reference_id,
        doc_type=doc_type,
        strategy=strategy,
        force=force,
    )
    if cache_hit_record is not None:
        extraction = _payload_to_extraction(
            cache_hit_record.payload,
            doc_type=doc_type,
            patient_id=patient_id,
            document_reference_id=document_reference_id,
        )
        return ExtractionResult(
            extraction=extraction,
            cache_hit=True,
            strategy_version=strategy,
            cross_check_results=[],
            fields_persisted=cache_hit_record.fields_persisted or 0,
            fields_dropped=cache_hit_record.fields_dropped or 0,
            record_id=cache_hit_record.id,
        )

    # Step 2: subject-match check (defense-in-depth).
    docref = await fhir_client.read("DocumentReference", document_reference_id, token=token)
    expected = f"Patient/{patient_id}"
    actual = docref.get("subject", {}).get("reference", "")
    if actual != expected:
        await _maybe_log(
            audit_logger,
            AuditEvent(
                request_id=rid,
                event_type=EventType.EXTRACTION_FAILED,
                physician_id=physician_id,
                patient_uuid=_safe_uuid(patient_id),
                failure_reason=f"subject_mismatch:expected={expected},actual={actual}",
            ),
        )
        raise SubjectMismatchError(
            f"DocumentReference subject {actual!r} does not match expected {expected!r}"
        )

    # Step 3: fetch + normalize.
    body, mimetype = await fhir_client.get_binary(document_reference_id, token=token)
    try:
        pages = normalize_to_images(body, mimetype)
    except UnsupportedFormatError:
        await _maybe_log(
            audit_logger,
            AuditEvent(
                request_id=rid,
                event_type=EventType.UNSUPPORTED_FORMAT,
                physician_id=physician_id,
                patient_uuid=_safe_uuid(patient_id),
                failure_reason=f"unsupported_mimetype:{mimetype}",
            ),
        )
        raise

    # Step 4: VLM extract. (mypy: cache-hit branch above returned early,
    # so this assignment isn't a redefinition at runtime.)
    if doc_type == "lab_pdf":
        extraction = await extract_lab(
            pages,
            patient_id=patient_id,
            document_reference_id=document_reference_id,
            chat_model=chat_model,
        )
    else:
        extraction = await extract_intake(
            pages,
            patient_id=patient_id,
            document_reference_id=document_reference_id,
            chat_model=chat_model,
        )

    # Step 5: OCR cross-check.
    ocr_words_by_page = ocr_pages(pages)
    citations = _all_citations(extraction)
    cross_check_results = cross_check_all(citations, ocr_words_by_page)
    failed_count = sum(1 for r in cross_check_results if not r.passed)
    persisted_count = len(citations) - failed_count

    # Step 6: persist.
    payload = _extraction_to_payload(extraction, ocr_words_by_page)
    confidences = _all_confidences(extraction)
    record = ExtractionRecord(
        document_reference_id=document_reference_id,
        doc_type=doc_type,
        strategy_version=strategy,
        is_current=True,
        payload=payload,
        confidence_min=min(confidences) if confidences else None,
        confidence_avg=(sum(confidences) / len(confidences)) if confidences else None,
        field_count=len(citations),
        fields_persisted=persisted_count,
        fields_dropped=failed_count,
    )
    # Look up existing-current to know whether to log CREATED vs REPLACED.
    async with pool.acquire() as conn:
        prior = await find_current(document_reference_id, conn=conn)
    await replace_current(record, pool=pool)

    # Step 7: audit.
    event_type = EventType.EXTRACTION_REPLACED if prior else EventType.EXTRACTION_CREATED
    await _maybe_log(
        audit_logger,
        AuditEvent(
            request_id=rid,
            event_type=event_type,
            physician_id=physician_id,
            patient_uuid=_safe_uuid(patient_id),
            tool_name="attach_and_extract",
            resource_count=len(citations),
            cost_usd=record.cost_usd,
        ),
    )

    return ExtractionResult(
        extraction=extraction,
        cache_hit=False,
        strategy_version=strategy,
        cross_check_results=cross_check_results,
        fields_persisted=persisted_count,
        fields_dropped=failed_count,
        record_id=record.id,
    )


# -- Helpers -----------------------------------------------------------------


async def _maybe_cache_hit(
    *,
    pool: asyncpg.Pool,
    document_reference_id: str,
    doc_type: DocType,
    strategy: str,
    force: bool,
) -> ExtractionRecord | None:
    if force:
        return None
    async with pool.acquire() as conn:
        existing = await find_current(document_reference_id, conn=conn)
    if existing is None:
        return None
    if existing.strategy_version != strategy or existing.doc_type != doc_type:
        return None  # stale strategy or wrong doc_type → re-extract
    return existing


def _model_id(chat_model: BaseChatModel) -> str:
    """Best-effort retrieval of the model identifier for strategy_version.

    LangChain chat models expose model id on different attributes
    depending on the provider (``model``, ``model_name``, etc.). Fall
    back to the class name so strategy_version is always deterministic
    even for adapter / mock chat models.
    """
    for attr in ("model", "model_name"):
        value = getattr(chat_model, attr, None)
        if isinstance(value, str) and value:
            return value
    return type(chat_model).__name__


async def _maybe_log(audit_logger: AuditLogger | None, event: AuditEvent) -> None:
    if audit_logger is None:
        return
    try:
        await audit_logger.log(event)
    except Exception:
        logger.exception("audit log write failed for event %s", event.event_type)


def _safe_uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def _all_citations(extraction: LabReport | IntakeForm) -> list[Citation]:
    """Collect every Citation in an extraction (any source_type), in document order."""
    if isinstance(extraction, LabReport):
        return [r.citation for r in extraction.results]
    # IntakeForm — top-level citations + per-row citations.
    out: list[Citation] = [
        extraction.demographics.citation,
        extraction.chief_concern_citation,
    ]
    out.extend(m.citation for m in extraction.current_medications)
    out.extend(a.citation for a in extraction.allergies)
    out.extend(f.citation for f in extraction.family_history)
    return out


def _all_confidences(extraction: LabReport | IntakeForm) -> list[float]:
    """Per-result confidence values. Only LabReport carries them today."""
    if isinstance(extraction, LabReport):
        return [r.confidence for r in extraction.results]
    return []


def _extraction_to_payload(
    extraction: LabReport | IntakeForm,
    ocr_words_by_page: dict[int, Any],
) -> dict[str, Any]:
    """Pydantic dump + OCR words sidecar for the JSONB column.

    The ``_ocr_words_by_page`` key is namespaced with an underscore so
    it never collides with a real LabReport / IntakeForm field. It's
    intentionally kept on the same row as the extraction so re-runs
    of the verifier can re-validate without re-OCRing.
    """
    payload = extraction.model_dump(mode="json")
    payload["_ocr_words_by_page"] = {
        str(page_num): [
            {"text": w.text, "conf": w.confidence, "bbox": list(w.bbox)} for w in words
        ]
        for page_num, words in ocr_words_by_page.items()
    }
    payload["_extraction_kind"] = (
        "lab_report" if isinstance(extraction, LabReport) else "intake_form"
    )
    return payload


def _payload_to_extraction(
    payload: dict[str, Any],
    *,
    doc_type: DocType,
    patient_id: str,
    document_reference_id: str,
) -> LabReport | IntakeForm:
    """Re-hydrate an extraction Pydantic model from a cached JSONB payload."""
    body = {k: v for k, v in payload.items() if not k.startswith("_")}
    # Re-pin patient_id and document_reference_id from the call args, not
    # the cached payload — the cache key is the doc_ref_id, but the same
    # document could in theory be linked to different patients across
    # encounters, and we want the call's patient_id to flow through.
    body["patient_id"] = patient_id
    body["document_reference_id"] = document_reference_id
    if doc_type == "lab_pdf":
        return LabReport.model_validate(body)
    return IntakeForm.model_validate(body)


__all__ = [
    "ExtractionResult",
    "SubjectMismatchError",
    "attach_and_extract",
]
