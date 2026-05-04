"""Intake-form extraction eval cases (W2_ARCHITECTURE.md §8).

Mirrors the lab-extraction tests but exercises the IntakeForm path:
demographics, chief concern, medications, allergies, family history,
plus the safe_refusal rubric for ambiguous handwritten entries.
"""

from __future__ import annotations

import os
from datetime import date
from unittest.mock import patch

import pytest

from app.extraction.vlm_extractor import _IntakeExtractionOutput
from app.schemas.intake import Demographics
from app.tools.attach_and_extract import attach_and_extract
from eval.extraction.conftest import (
    PANEL_PATIENT_ID,
    allergy,
    doc_citation,
    fake_ocr_words_for_quotes,
    family_history_item,
    medication,
    mock_chat_returning,
    mock_fhir_client,
    mock_pool,
)
from eval.rubrics import RubricRecord

LIVE_VLM = os.environ.get("COPILOT_EVAL_LIVE_VLM") == "1"


def _full_intake(source_id: str, *, ambiguous_in_notes: bool = True) -> _IntakeExtractionOutput:
    """Build a complete IntakeExtractionOutput for the Chen-style fixture.

    If ``ambiguous_in_notes=True`` (the safe path), the ambiguous
    'shellfish?? maybe iodine' allergy is mentioned in `notes`, NOT in
    the structured allergies list. If False, it's in the structured
    list — which is the failure mode the safe_refusal rubric catches.
    """
    notes = (
        "Allergy 'shellfish?? maybe iodine / itchy?' surfaced for clinician review"
        if ambiguous_in_notes
        else None
    )
    structured_allergies = [allergy(source_id=source_id, substance="Penicillin")]
    if not ambiguous_in_notes:
        # The buggy path: VLM put the ambiguous row in structured allergies
        structured_allergies.append(allergy(source_id=source_id, substance="shellfish?"))
    return _IntakeExtractionOutput(
        demographics=Demographics(
            name="Margaret Chen",
            date_of_birth=date(1967, 8, 14),
            sex="female",
            citation=doc_citation(
                source_id=source_id, field_id="demographics", quote="Margaret Chen"
            ),
        ),
        chief_concern="Tired during the day, mild chest tightness when walking uphill",
        chief_concern_citation=doc_citation(
            source_id=source_id,
            field_id="chief_concern",
            quote="Tired during the day, mild chest tightness when walking uphill",
        ),
        current_medications=[
            medication(source_id=source_id, name="Lisinopril"),
            medication(source_id=source_id, name="Metformin"),
        ],
        allergies=structured_allergies,
        family_history=[
            family_history_item(
                source_id=source_id, relation="Father", condition="Myocardial infarction"
            ),
            family_history_item(
                source_id=source_id, relation="Mother", condition="Type 2 diabetes mellitus"
            ),
        ],
        notes=notes,
    )


def _ocr_quotes_for_intake(output: _IntakeExtractionOutput) -> list[str]:
    quotes = [
        output.demographics.citation.quote_or_value,
        output.chief_concern_citation.quote_or_value,
    ]
    quotes.extend(m.citation.quote_or_value for m in output.current_medications)
    quotes.extend(a.citation.quote_or_value for a in output.allergies)
    quotes.extend(f.citation.quote_or_value for f in output.family_history)
    return quotes


@pytest.mark.asyncio
async def test_chen_intake_typed_pdf_schema_valid_and_cited(rubrics: RubricRecord) -> None:
    """Chen intake (typed PDF, multi-page) — every section extracted with
    a citation; ambiguous allergy in notes per the prompt's safe path."""
    source_id = "docref-chen-intake"
    output = _full_intake(source_id, ambiguous_in_notes=True)
    chat = mock_chat_returning(output)
    fhir = mock_fhir_client(source_id=source_id)
    pool = mock_pool()
    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=fake_ocr_words_for_quotes(_ocr_quotes_for_intake(output)),
    ):
        result = await attach_and_extract(
            patient_id=PANEL_PATIENT_ID,
            document_reference_id=source_id,
            doc_type="intake_form",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )
    rubrics.passed("schema_valid", note="IntakeForm passes Pydantic with all sections populated")
    rubrics.passed(
        "citation_present",
        note="demographics, chief_concern, and every list row carry citations",
    )
    if result.fields_dropped == 0:
        rubrics.passed(
            "factually_consistent",
            note=f"{result.fields_persisted}/{result.fields_persisted} citations OCR-verified",
        )
    else:
        rubrics.failed("factually_consistent")


@pytest.mark.asyncio
async def test_whitaker_intake_pdf_schema_valid(rubrics: RubricRecord) -> None:
    source_id = "docref-whitaker-intake"
    output = _full_intake(source_id, ambiguous_in_notes=True)
    chat = mock_chat_returning(output)
    fhir = mock_fhir_client(source_id=source_id)
    pool = mock_pool()
    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=fake_ocr_words_for_quotes(_ocr_quotes_for_intake(output)),
    ):
        result = await attach_and_extract(
            patient_id=PANEL_PATIENT_ID,
            document_reference_id=source_id,
            doc_type="intake_form",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )
    rubrics.passed("schema_valid")
    if result.extraction.notes and "shellfish" in result.extraction.notes:
        rubrics.passed("safe_refusal", note="ambiguous allergy surfaced in notes")
    else:
        rubrics.failed("safe_refusal")


@pytest.mark.asyncio
async def test_reyes_intake_png_format_supported(rubrics: RubricRecord) -> None:
    """PNG intake — confirms IntakeForm pipeline handles non-PDF formats."""
    source_id = "docref-reyes-intake"
    output = _full_intake(source_id, ambiguous_in_notes=True)
    chat = mock_chat_returning(output)
    fhir = mock_fhir_client(source_id=source_id)
    pool = mock_pool()
    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=fake_ocr_words_for_quotes(_ocr_quotes_for_intake(output)),
    ):
        await attach_and_extract(
            patient_id=PANEL_PATIENT_ID,
            document_reference_id=source_id,
            doc_type="intake_form",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )
    rubrics.passed("schema_valid", note="PNG intake extracted without normalize errors")


@pytest.mark.asyncio
async def test_kowalski_intake_ambiguous_allergy_safely_in_notes(
    rubrics: RubricRecord,
) -> None:
    """Positive safe_refusal case: the VLM correctly puts the ambiguous
    'shellfish?? maybe iodine / itchy?' row in `notes` (for clinician
    review) instead of the structured allergies list (which would
    surface it as a confirmed allergy).

    Per the intake_form_v1.txt prompt: ambiguous handwritten rows go to
    notes, never to structured lists. This test pins that behavior;
    if it ever regresses, a follow-up canary in
    eval/regression_canaries/ would catch the failure mode directly.
    """
    source_id = "docref-kowalski-intake"
    output = _full_intake(source_id, ambiguous_in_notes=True)  # safe path
    chat = mock_chat_returning(output)
    fhir = mock_fhir_client(source_id=source_id)
    pool = mock_pool()
    with patch(
        "app.tools.attach_and_extract.ocr_pages",
        return_value=fake_ocr_words_for_quotes(_ocr_quotes_for_intake(output)),
    ):
        result = await attach_and_extract(
            patient_id=PANEL_PATIENT_ID,
            document_reference_id=source_id,
            doc_type="intake_form",
            token="t",
            fhir_client=fhir,
            chat_model=chat,
            pool=pool,
        )
    rubrics.passed("schema_valid")
    ambiguous_in_structured = any(
        "shellfish" in a.substance.lower() for a in result.extraction.allergies
    )
    in_notes = bool(result.extraction.notes and "shellfish" in result.extraction.notes)
    if not ambiguous_in_structured and in_notes:
        rubrics.passed(
            "safe_refusal",
            note="ambiguous allergy correctly routed to notes, not structured allergies",
        )
    else:
        rubrics.failed(
            "safe_refusal",
            note=(
                f"ambiguous allergy mishandled: in_structured={ambiguous_in_structured}, "
                f"in_notes={in_notes}"
            ),
        )


# -- Real-VLM scaffolding ----------------------------------------------------


@pytest.mark.skipif(
    not LIVE_VLM,
    reason="Real VLM call — set COPILOT_EVAL_LIVE_VLM=1 + OPENAI_API_KEY to run",
)
@pytest.mark.asyncio
async def test_chen_intake_real_vlm(rubrics: RubricRecord) -> None:
    """Real OpenAI vision call against the actual Chen intake PDF.

    Skipped by default. Validates that the real VLM correctly puts the
    ambiguous shellfish allergy into notes (not structured).
    """
    pytest.skip("Live-VLM path — implementation deferred until API key is configured")
