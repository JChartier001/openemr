"""Citation schemas for Week 2 document and guideline evidence."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

BBox = Annotated[list[float], Field(min_length=4, max_length=4)]


class EvidenceCitation(BaseModel):
    """Machine-readable source citation required for every extracted fact."""

    model_config = ConfigDict(extra="forbid")

    source_type: Literal["fhir", "document", "guideline"]
    source_id: str
    page_or_section: int | str | None = None
    field_or_chunk_id: str
    claim: str
    quote_or_value: str
    bbox: BBox | None = Field(default=None)

    @model_validator(mode="after")
    def validate_document_bbox(self) -> EvidenceCitation:
        if self.source_type == "document" and self.bbox is None:
            raise ValueError("bbox is required when source_type='document'")
        return self
