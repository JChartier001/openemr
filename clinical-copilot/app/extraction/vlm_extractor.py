"""VLM extraction — turn page images into validated LabReport / IntakeForm.

Per W2_ARCHITECTURE.md §3.1. The wrapper:

1. Builds a LangChain ``HumanMessage`` carrying the document_reference_id
   plus base64-encoded PNG data URLs for every page image.
2. Asks the chat model for structured output matching an internal
   ``_LabExtractionOutput`` / ``_IntakeExtractionOutput`` (stripped-down
   shapes — patient_id and document_reference_id are not VLM-supplied,
   the wrapper fills them in from the call args).
3. Pydantic validates the response. Any schema violation (missing bbox,
   invalid sex enum, etc.) raises ``ValidationError``, which the caller
   surfaces as an EXTRACTION_FAILED audit event.

The chat model is passed in by the caller (Phase D4's ``attach_and_extract``
tool wires it from ``app.config.init_chat_model``). This keeps the
extractor pure — easy to unit-test with a mock chat model.
"""

from __future__ import annotations

import base64
import io
from typing import Any, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from app.extraction.normalize import PageImage
from app.extraction.prompts import load_prompt
from app.extraction.strategy import INTAKE_PROMPT_VERSION, LAB_PROMPT_VERSION
from app.schemas import IntakeForm, LabReport
from app.schemas.citation import Citation
from app.schemas.intake import Allergy, Demographics, FamilyHistoryItem, Medication
from app.schemas.lab import LabResult

T = TypeVar("T", bound=BaseModel)


# -- Internal LLM-output shapes ----------------------------------------------
# These mirror LabReport / IntakeForm but omit patient_id and
# document_reference_id, which the VLM has no business inventing — the
# wrapper supplies them from the call context.


class _LabExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    results: list[LabResult]
    notes: str | None = None


class _IntakeExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    demographics: Demographics
    chief_concern: str
    chief_concern_citation: Citation
    current_medications: list[Medication]
    allergies: list[Allergy]
    family_history: list[FamilyHistoryItem]
    notes: str | None = None


# -- Public API --------------------------------------------------------------


async def extract_lab(
    pages: list[PageImage],
    *,
    patient_id: str,
    document_reference_id: str,
    chat_model: BaseChatModel,
) -> LabReport:
    """Extract a LabReport from the given page images."""
    if not pages:
        raise ValueError("extract_lab: pages must be non-empty")
    output = await _call_vlm(
        pages=pages,
        prompt=load_prompt("lab_pdf", LAB_PROMPT_VERSION),
        document_reference_id=document_reference_id,
        output_schema=_LabExtractionOutput,
        chat_model=chat_model,
    )
    return LabReport(
        patient_id=patient_id,
        document_reference_id=document_reference_id,
        results=output.results,
        notes=output.notes,
    )


async def extract_intake(
    pages: list[PageImage],
    *,
    patient_id: str,
    document_reference_id: str,
    chat_model: BaseChatModel,
) -> IntakeForm:
    """Extract an IntakeForm from the given page images."""
    if not pages:
        raise ValueError("extract_intake: pages must be non-empty")
    output = await _call_vlm(
        pages=pages,
        prompt=load_prompt("intake_form", INTAKE_PROMPT_VERSION),
        document_reference_id=document_reference_id,
        output_schema=_IntakeExtractionOutput,
        chat_model=chat_model,
    )
    return IntakeForm(
        patient_id=patient_id,
        document_reference_id=document_reference_id,
        demographics=output.demographics,
        chief_concern=output.chief_concern,
        chief_concern_citation=output.chief_concern_citation,
        current_medications=output.current_medications,
        allergies=output.allergies,
        family_history=output.family_history,
        notes=output.notes,
    )


# -- Internal helpers --------------------------------------------------------


async def _call_vlm(
    *,
    pages: list[PageImage],
    prompt: str,
    document_reference_id: str,
    output_schema: type[T],
    chat_model: BaseChatModel,
) -> T:
    """Invoke the chat model with structured-output schema enforced."""
    structured = chat_model.with_structured_output(output_schema)
    user_content: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"document_reference_id (use this verbatim in every "
                f"citation.source_id): {document_reference_id}\n\n"
                f"Extract the document. Return only the structured JSON."
            ),
        },
        *[
            {"type": "image_url", "image_url": {"url": _page_to_data_url(page)}}
            for page in pages
        ],
    ]
    messages = [
        SystemMessage(content=prompt),
        HumanMessage(content=user_content),  # type: ignore[arg-type]
    ]
    result = await structured.ainvoke(messages)
    if not isinstance(result, output_schema):
        # Defensive: with_structured_output normally returns the model
        # instance, but some method= variants return dicts. Coerce.
        result = output_schema.model_validate(result)
    return result


def _page_to_data_url(page: PageImage) -> str:
    """Encode a PageImage as a base64 PNG data URL for VLM consumption."""
    buf = io.BytesIO()
    page.image.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"
