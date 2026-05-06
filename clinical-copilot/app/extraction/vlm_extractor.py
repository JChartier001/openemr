"""Vision-model extraction adapter for Week 2 documents."""

from __future__ import annotations

import base64
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from app.schemas.intake import IntakeForm
from app.schemas.lab import LabReport

from .normalize import PageImage
from .strategy import DocType


class ExtractionUnavailableError(RuntimeError):
    """Raised when live VLM extraction is not configured."""


SYSTEM_PROMPT = """\
You extract facts from synthetic clinical documents for a read-only OpenEMR
Clinical Co-Pilot. Return only facts visibly supported by the page images.
Every extracted field must include a source citation with source_type=document,
the provided document_reference_id, page number, field id, verbatim quote or
value, and bbox. Bboxes must be normalized page coordinates [x1, y1, x2, y2]
from the top-left of the page image. If a value is unreadable, omit it rather
than guessing.
"""


def schema_for_doc_type(doc_type: DocType) -> type[BaseModel]:
    if doc_type == "lab_pdf":
        return LabReport
    return IntakeForm


class VisionExtractor:
    def __init__(self, *, model: str, api_key: str, detail: str = "auto") -> None:
        self._model = model
        self._api_key = api_key
        self._detail = detail

    async def extract(
        self,
        *,
        patient_id: str,
        document_reference_id: str,
        doc_type: DocType,
        pages: list[PageImage],
    ) -> BaseModel:
        from langchain.chat_models import init_chat_model

        schema = schema_for_doc_type(doc_type)
        chat = init_chat_model(self._model, api_key=self._api_key, temperature=1)
        structured = chat.with_structured_output(schema)
        content = self._content(
            patient_id=patient_id,
            document_reference_id=document_reference_id,
            doc_type=doc_type,
            pages=pages,
            validation_hint=None,
        )
        last_validation_error: ValidationError | None = None
        for attempt in range(2):
            try:
                result = await structured.ainvoke(
                    [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=content)]
                )
                if isinstance(result, schema):
                    return result
                if isinstance(result, dict):
                    return schema.model_validate(result)
                raise ExtractionUnavailableError(
                    f"vision extractor returned unsupported type {type(result).__name__}"
                )
            except ValidationError as exc:
                last_validation_error = exc
                if attempt == 0:
                    content = self._content(
                        patient_id=patient_id,
                        document_reference_id=document_reference_id,
                        doc_type=doc_type,
                        pages=pages,
                        validation_hint=(
                            "Previous output failed strict schema validation. "
                            "Retry with only allowed enum values and required citations. "
                            "For lab abnormal_flag use only L, H, N, C, or null."
                        ),
                    )
                    continue
                raise
        if last_validation_error is not None:
            raise last_validation_error
        raise ExtractionUnavailableError("vision extractor did not return a result")

    def _content(
        self,
        *,
        patient_id: str,
        document_reference_id: str,
        doc_type: DocType,
        pages: list[PageImage],
        validation_hint: str | None,
    ) -> list[str | dict[Any, Any]]:
        text = (
            f"patient_id={patient_id}\n"
            f"document_reference_id={document_reference_id}\n"
            f"doc_type={doc_type}\n"
            "Extract into the requested strict schema."
        )
        if validation_hint is not None:
            text += f"\n{validation_hint}"
        content: list[str | dict[Any, Any]] = [
            {
                "type": "text",
                "text": text,
            }
        ]
        for page in pages:
            encoded = base64.b64encode(page.data).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{page.content_type};base64,{encoded}",
                        "detail": self._detail,
                    },
                }
            )
        return content


class UnconfiguredVisionExtractor:
    async def extract(
        self,
        *,
        patient_id: str,
        document_reference_id: str,
        doc_type: DocType,
        pages: list[PageImage],
    ) -> BaseModel:
        _ = (patient_id, document_reference_id, doc_type, pages)
        raise ExtractionUnavailableError("COPILOT_LLM_API_KEY is required for live extraction")
