"""Unit tests for the attach_and_extract tool.

End-to-end mocked: FHIR client, chat model, Postgres pool, audit logger.
The real-document path is exercised in the Phase D5 eval cases.
"""

from __future__ import annotations

import io
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from PIL import Image

from app.audit.models import EventType
from app.extraction.normalize import UnsupportedFormatError
from app.extraction.ocr_check import OCRWord
from app.schemas.citation import Citation
from app.schemas.intake import Allergy, Demographics, FamilyHistoryItem, Medication
from app.schemas.lab import LabResult
from app.tools.attach_and_extract import (
    ExtractionResult,
    SubjectMismatchError,
    attach_and_extract,
)

# Use a hex string that's also a valid UUID so audit's UUID parsing works.
PATIENT_ID = "a1a5e99e-d878-44c4-af84-202852020ba4"
DOC_REF_ID = "docref-deadbeef"


# -- Fixtures / mocks --------------------------------------------------------


def _png_bytes(w: int = 100, h: int = 50) -> bytes:
    img = Image.new("RGB", (w, h), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _doc_citation(field_id: str = "results[0]", quote: str = "8.7") -> Citation:
    return Citation(
        source_type="document",
        source_id=DOC_REF_ID,
        page_or_section=1,
        field_or_chunk_id=field_id,
        claim=f"Value: {quote}",
        quote_or_value=quote,
        bbox=(100.0, 100.0, 200.0, 130.0),
    )


def _lab_result(quote: str = "8.7", test_name: str = "HbA1c") -> LabResult:
    return LabResult(
        test_name=test_name,
        value=8.7,
        unit="%",
        reference_range="<7.0",
        collection_date=date(2026, 4, 22),
        abnormal_flag="H",
        confidence=0.95,
        citation=_doc_citation(quote=quote),
    )


def _mock_chat_for_lab(results: list[LabResult] | None = None) -> MagicMock:
    """Mock chat that, via with_structured_output(...).ainvoke(), returns a
    _LabExtractionOutput with the supplied results."""
    from app.extraction.vlm_extractor import _LabExtractionOutput

    output = _LabExtractionOutput(results=results or [_lab_result()], notes=None)
    structured = MagicMock()
    structured.ainvoke = AsyncMock(return_value=output)
    chat = MagicMock()
    chat.with_structured_output = MagicMock(return_value=structured)
    chat.model = "gpt-5.2"
    return chat


def _mock_chat_for_intake() -> MagicMock:
    from app.extraction.vlm_extractor import _IntakeExtractionOutput

    output = _IntakeExtractionOutput(
        demographics=Demographics(
            name="Margaret Chen",
            date_of_birth=date(1967, 8, 14),
            sex="female",
            citation=_doc_citation("demographics", "Chen Margaret"),
        ),
        chief_concern="Tired and short of breath",
        chief_concern_citation=_doc_citation("chief_concern", "Tired"),
        current_medications=[
            Medication(
                name="Lisinopril",
                dose="10 mg",
                frequency="PO daily",
                citation=_doc_citation("medications[0]", "Lisinopril"),
            )
        ],
        allergies=[
            Allergy(
                substance="Penicillin",
                reaction="Hives",
                citation=_doc_citation("allergies[0]", "Penicillin"),
            )
        ],
        family_history=[
            FamilyHistoryItem(
                relation="Father",
                condition="MI",
                citation=_doc_citation("family_history[0]", "Father"),
            )
        ],
        notes=None,
    )
    structured = MagicMock()
    structured.ainvoke = AsyncMock(return_value=output)
    chat = MagicMock()
    chat.with_structured_output = MagicMock(return_value=structured)
    chat.model = "gpt-5.2"
    return chat


def _mock_fhir_client(*, subject_uuid: str = PATIENT_ID, body: bytes | None = None) -> MagicMock:
    fhir = MagicMock()
    fhir.read = AsyncMock(
        return_value={
            "resourceType": "DocumentReference",
            "id": DOC_REF_ID,
            "subject": {"reference": f"Patient/{subject_uuid}"},
        }
    )
    fhir.get_binary = AsyncMock(
        return_value=(body or _png_bytes(), "image/png")
    )
    return fhir


def _mock_pool(existing_record: Any = None) -> MagicMock:
    """Mock Postgres pool. ``existing_record`` is what find_current returns."""
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=None)  # _row_to_record needs raw row
    conn.execute = AsyncMock(return_value="UPDATE 0")
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=transaction)

    pool_acquire = MagicMock()
    pool_acquire.__aenter__ = AsyncMock(return_value=conn)
    pool_acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=pool_acquire)
    return pool


# Patch ocr_pages to avoid running real OCR in unit tests — that's
# ~250ms per call and we want unit tests to stay snappy. Real OCR is
# tested in test_extraction_ocr_check.py and exercised end-to-end by
# the eval cases in Phase D5.
def _fake_ocr_words_for_quote(quote: str) -> dict[int, list[OCRWord]]:
    return {1: [OCRWord(text=quote, confidence=0.95, bbox=(105.0, 105.0, 195.0, 125.0))]}


# -- Tests -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lab_extraction_full_flow_no_cache_hit() -> None:
    fhir = _mock_fhir_client()
    chat = _mock_chat_for_lab([_lab_result(quote="8.7")])
    pool = _mock_pool()

    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=_fake_ocr_words_for_quote("8.7"),
    ):
        result = await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="lab_pdf",
            token="bearer-token",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )

    assert isinstance(result, ExtractionResult)
    assert result.cache_hit is False
    assert result.extraction.patient_id == PATIENT_ID
    assert result.extraction.document_reference_id == DOC_REF_ID
    assert len(result.extraction.results) == 1
    assert result.fields_persisted == 1
    assert result.fields_dropped == 0


@pytest.mark.asyncio
async def test_intake_extraction_full_flow() -> None:
    fhir = _mock_fhir_client()
    chat = _mock_chat_for_intake()
    pool = _mock_pool()

    # Provide OCR words covering every quoted bbox region.
    fake_ocr = {
        1: [
            OCRWord(text=q, confidence=0.95, bbox=(105.0, 105.0, 195.0, 125.0))
            for q in ["chen", "margaret", "tired", "lisinopril", "penicillin", "father"]
        ]
    }
    with patch("app.tools.attach_and_extract.ocr_pages", return_value=fake_ocr):
        result = await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="intake_form",
            token="bearer-token",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )

    assert result.cache_hit is False
    assert result.extraction.demographics.name == "Margaret Chen"
    assert len(result.extraction.current_medications) == 1


@pytest.mark.asyncio
async def test_subject_mismatch_raises_and_does_not_call_vlm() -> None:
    """If DocumentReference.subject points at a different patient, refuse."""
    fhir = _mock_fhir_client(subject_uuid="ffffffff-ffff-ffff-ffff-ffffffffffff")
    chat = _mock_chat_for_lab()
    pool = _mock_pool()
    audit = AsyncMock()

    with pytest.raises(SubjectMismatchError, match="subject"):
        await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="lab_pdf",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
            audit_logger=audit,
        )

    # Critical: VLM was NEVER called.
    assert chat.with_structured_output.call_count == 0
    fhir.get_binary.assert_not_called()
    # And we audited the failure.
    audit.log.assert_awaited_once()
    logged_event = audit.log.call_args[0][0]
    assert logged_event.event_type == EventType.EXTRACTION_FAILED
    assert "subject_mismatch" in (logged_event.failure_reason or "")


@pytest.mark.asyncio
async def test_unsupported_format_raises_before_vlm_call() -> None:
    fhir = _mock_fhir_client()
    fhir.get_binary = AsyncMock(return_value=(b"x", "application/zip"))
    chat = _mock_chat_for_lab()
    pool = _mock_pool()
    audit = AsyncMock()

    with pytest.raises(UnsupportedFormatError):
        await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="lab_pdf",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
            audit_logger=audit,
        )

    # VLM never called.
    assert chat.with_structured_output.call_count == 0
    # Audit event written for the unsupported format.
    audit.log.assert_awaited_once()
    assert audit.log.call_args[0][0].event_type == EventType.UNSUPPORTED_FORMAT


@pytest.mark.asyncio
async def test_audit_logs_extraction_created_on_first_extraction() -> None:
    fhir = _mock_fhir_client()
    chat = _mock_chat_for_lab([_lab_result(quote="8.7")])
    pool = _mock_pool()
    audit = AsyncMock()

    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=_fake_ocr_words_for_quote("8.7"),
    ):
        await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="lab_pdf",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
            audit_logger=audit,
        )

    audit.log.assert_awaited_once()
    event = audit.log.call_args[0][0]
    assert event.event_type == EventType.EXTRACTION_CREATED
    assert event.tool_name == "attach_and_extract"


@pytest.mark.asyncio
async def test_ocr_failures_recorded_in_fields_dropped() -> None:
    """OCR returns text that doesn't match the VLM's quote — citation
    fails the cross-check; fields_dropped reflects the count."""
    fhir = _mock_fhir_client()
    chat = _mock_chat_for_lab([_lab_result(quote="8.7"), _lab_result(quote="missing-fact")])
    pool = _mock_pool()
    # OCR only finds "8.7"; the second result's quote "missing-fact" has no match.
    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=_fake_ocr_words_for_quote("8.7"),
    ):
        result = await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="lab_pdf",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )
    assert result.fields_persisted == 1
    assert result.fields_dropped == 1
    failed = [r for r in result.cross_check_results if not r.passed]
    assert len(failed) == 1


@pytest.mark.asyncio
async def test_force_true_bypasses_cache_lookup() -> None:
    """force=True must skip the cache entirely, even if a current row
    exists at the matching strategy_version."""
    fhir = _mock_fhir_client()
    chat = _mock_chat_for_lab()
    pool = _mock_pool()

    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=_fake_ocr_words_for_quote("8.7"),
    ), patch(
        "app.tools.attach_and_extract.find_current",
        AsyncMock(return_value=None),
    ) as find_mock:
        await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="lab_pdf",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
            force=True,
        )
    # force=True → cache lookup BYPASSED for the cache-hit-check, but still
    # called for the prior-record lookup (to know whether to log CREATED vs REPLACED).
    # So find_current is called AT MOST once (the prior-record lookup), not twice.
    assert find_mock.await_count <= 1
    # And the VLM definitely ran.
    chat.with_structured_output.assert_called_once()


@pytest.mark.asyncio
async def test_extract_returns_record_id_for_audit_trail() -> None:
    fhir = _mock_fhir_client()
    chat = _mock_chat_for_lab()
    pool = _mock_pool()

    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=_fake_ocr_words_for_quote("8.7"),
    ):
        result = await attach_and_extract(
            patient_id=PATIENT_ID,
            document_reference_id=DOC_REF_ID,
            doc_type="lab_pdf",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )
    assert isinstance(result.record_id, UUID)
