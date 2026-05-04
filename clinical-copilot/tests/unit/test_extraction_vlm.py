"""Unit tests for VLM extraction wrapper.

Mocks the chat model — these tests do not call any real LLM. The
end-to-end VLM behavior (real OpenAI vision call against fixture PDFs)
is verified in the Phase D5 eval cases.
"""

from __future__ import annotations

import base64
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from app.extraction.normalize import PageImage
from app.extraction.vlm_extractor import (
    _LabExtractionOutput,
    _page_to_data_url,
    extract_intake,
    extract_lab,
)
from app.schemas.citation import Citation
from app.schemas.intake import Allergy, Demographics, FamilyHistoryItem, Medication
from app.schemas.lab import LabResult


def _page(width: int = 100, height: int = 50) -> PageImage:
    return PageImage(
        page_number=1,
        width=width,
        height=height,
        image=Image.new("RGB", (width, height), "white"),
    )


def _doc_citation(field_id: str = "results[0]", claim: str = "claim") -> Citation:
    return Citation(
        source_type="document",
        source_id="docref-fixture",
        page_or_section=1,
        field_or_chunk_id=field_id,
        claim=claim,
        quote_or_value="some verbatim",
        bbox=(0.0, 0.0, 100.0, 20.0),
    )


def _make_lab_result(test_name: str = "HbA1c") -> LabResult:
    return LabResult(
        test_name=test_name,
        value=8.7,
        unit="%",
        reference_range="<7.0",
        collection_date=date(2026, 4, 22),
        abnormal_flag="H",
        confidence=0.95,
        citation=_doc_citation(claim=f"{test_name} 8.7%"),
    )


def _mock_chat_returning(output: Any) -> MagicMock:
    """Build a mock chat model whose with_structured_output(...).ainvoke() returns `output`."""
    structured = MagicMock()
    structured.ainvoke = AsyncMock(return_value=output)
    chat = MagicMock()
    chat.with_structured_output = MagicMock(return_value=structured)
    return chat


# -- extract_lab --------------------------------------------------------------


@pytest.mark.asyncio
async def test_extract_lab_assembles_full_lab_report() -> None:
    fake_output = _LabExtractionOutput(
        results=[_make_lab_result("HbA1c"), _make_lab_result("LDL")],
        notes=None,
    )
    chat = _mock_chat_returning(fake_output)
    pages = [_page()]
    report = await extract_lab(
        pages,
        patient_id="patient-uuid-abc",
        document_reference_id="docref-fixture",
        chat_model=chat,
    )
    assert report.patient_id == "patient-uuid-abc"
    assert report.document_reference_id == "docref-fixture"
    assert len(report.results) == 2
    assert {r.test_name for r in report.results} == {"HbA1c", "LDL"}


@pytest.mark.asyncio
async def test_extract_lab_passes_internal_schema_to_with_structured_output() -> None:
    """The wrapper must request the internal _LabExtractionOutput schema —
    NOT the public LabReport (which has patient_id/document_reference_id
    that the LLM has no business inventing)."""
    chat = _mock_chat_returning(_LabExtractionOutput(results=[], notes=None))
    await extract_lab(
        [_page()],
        patient_id="p1",
        document_reference_id="d1",
        chat_model=chat,
    )
    chat.with_structured_output.assert_called_once_with(_LabExtractionOutput)


@pytest.mark.asyncio
async def test_extract_lab_user_message_contains_doc_ref_id_and_image() -> None:
    chat = _mock_chat_returning(_LabExtractionOutput(results=[], notes=None))
    await extract_lab(
        [_page()],
        patient_id="p1",
        document_reference_id="docref-deadbeef",
        chat_model=chat,
    )
    structured = chat.with_structured_output.return_value
    [(messages,), _kwargs] = structured.ainvoke.call_args
    # Two messages: System + Human
    assert len(messages) == 2
    user_content = messages[1].content
    # First content block is text mentioning the doc ref id
    assert user_content[0]["type"] == "text"
    assert "docref-deadbeef" in user_content[0]["text"]
    # Followed by exactly one image (we passed one page)
    image_blocks = [c for c in user_content if c.get("type") == "image_url"]
    assert len(image_blocks) == 1
    assert image_blocks[0]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_extract_lab_multi_page_includes_all_images() -> None:
    chat = _mock_chat_returning(_LabExtractionOutput(results=[], notes=None))
    pages = [_page(), _page(), _page()]
    await extract_lab(pages, patient_id="p", document_reference_id="d", chat_model=chat)
    structured = chat.with_structured_output.return_value
    [(messages,), _] = structured.ainvoke.call_args
    image_blocks = [c for c in messages[1].content if c.get("type") == "image_url"]
    assert len(image_blocks) == 3


@pytest.mark.asyncio
async def test_extract_lab_empty_results_passes_through() -> None:
    """Unreadable doc → empty results + notes; wrapper preserves both."""
    chat = _mock_chat_returning(
        _LabExtractionOutput(results=[], notes="page is illegible")
    )
    report = await extract_lab(
        [_page()],
        patient_id="p1",
        document_reference_id="d1",
        chat_model=chat,
    )
    assert report.results == []
    assert report.notes == "page is illegible"


@pytest.mark.asyncio
async def test_extract_lab_rejects_empty_pages() -> None:
    chat = _mock_chat_returning(_LabExtractionOutput(results=[], notes=None))
    with pytest.raises(ValueError, match="non-empty"):
        await extract_lab([], patient_id="p", document_reference_id="d", chat_model=chat)


# -- extract_intake ----------------------------------------------------------


def _full_intake_output() -> Any:
    from app.extraction.vlm_extractor import _IntakeExtractionOutput

    return _IntakeExtractionOutput(
        demographics=Demographics(
            name="Margaret Chen",
            date_of_birth=date(1967, 8, 14),
            sex="female",
            citation=_doc_citation("demographics", "Margaret Chen, DOB 1967-08-14"),
        ),
        chief_concern="Tired and short of breath",
        chief_concern_citation=_doc_citation("chief_concern", "Tired and short of breath"),
        current_medications=[
            Medication(
                name="Lisinopril",
                dose="10 mg",
                frequency="PO daily",
                citation=_doc_citation("medications[0]"),
            )
        ],
        allergies=[
            Allergy(
                substance="Penicillin", reaction="Hives", citation=_doc_citation("allergies[0]")
            )
        ],
        family_history=[
            FamilyHistoryItem(
                relation="Father",
                condition="Myocardial infarction",
                citation=_doc_citation("family_history[0]"),
            )
        ],
        notes=None,
    )


@pytest.mark.asyncio
async def test_extract_intake_assembles_full_intake_form() -> None:
    chat = _mock_chat_returning(_full_intake_output())
    form = await extract_intake(
        [_page()],
        patient_id="patient-uuid-abc",
        document_reference_id="docref-intake-1",
        chat_model=chat,
    )
    assert form.patient_id == "patient-uuid-abc"
    assert form.document_reference_id == "docref-intake-1"
    assert form.demographics.name == "Margaret Chen"
    assert form.chief_concern == "Tired and short of breath"
    assert len(form.current_medications) == 1
    assert len(form.allergies) == 1
    assert len(form.family_history) == 1


@pytest.mark.asyncio
async def test_extract_intake_with_notes_for_ambiguous_rows() -> None:
    """Per the prompt, ambiguous handwritten rows go to `notes`, not the
    structured lists."""
    output = _full_intake_output()
    output.notes = "Allergy 'shellfish?? maybe iodine' surfaced for clinician review"
    chat = _mock_chat_returning(output)
    form = await extract_intake(
        [_page()], patient_id="p", document_reference_id="d", chat_model=chat
    )
    assert form.notes is not None
    assert "shellfish" in form.notes


@pytest.mark.asyncio
async def test_extract_intake_rejects_empty_pages() -> None:
    chat = _mock_chat_returning(_full_intake_output())
    with pytest.raises(ValueError, match="non-empty"):
        await extract_intake(
            [], patient_id="p", document_reference_id="d", chat_model=chat
        )


# -- _page_to_data_url -------------------------------------------------------


def test_page_to_data_url_format() -> None:
    page = _page(width=10, height=10)
    url = _page_to_data_url(page)
    assert url.startswith("data:image/png;base64,")
    # Decode the base64 portion and confirm it's a real PNG.
    payload = url.split(",", 1)[1]
    raw = base64.b64decode(payload)
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"


def test_page_to_data_url_preserves_image_content() -> None:
    """Encoded data must round-trip back to the same dimensions + mode."""
    import io

    page = _page(width=37, height=42)
    url = _page_to_data_url(page)
    payload = url.split(",", 1)[1]
    decoded = Image.open(io.BytesIO(base64.b64decode(payload)))
    assert decoded.size == (37, 42)
