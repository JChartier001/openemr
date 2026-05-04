"""Unit tests for the Week 2 Citation model."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.citation import Citation


def _fhir_citation(**overrides: object) -> Citation:
    base: dict[str, object] = {
        "source_type": "fhir",
        "source_id": "obs-1234",
        "field_or_chunk_id": "valueQuantity.value",
        "claim": "A1C is 8.4",
        "quote_or_value": "8.4",
    }
    base.update(overrides)
    return Citation(**base)  # type: ignore[arg-type]


def _doc_citation(**overrides: object) -> Citation:
    base: dict[str, object] = {
        "source_type": "document",
        "source_id": "docref-abc",
        "page_or_section": 1,
        "field_or_chunk_id": "results[0].value",
        "claim": "HbA1c 8.7% on April 28",
        "quote_or_value": "HbA1c    8.7 %    H    (<7.0)",
        "bbox": (142.5, 320.1, 388.7, 342.3),
    }
    base.update(overrides)
    return Citation(**base)  # type: ignore[arg-type]


def test_fhir_citation_minimal_no_bbox() -> None:
    c = _fhir_citation()
    assert c.source_type == "fhir"
    assert c.bbox is None
    assert c.page_or_section is None


def test_document_citation_with_bbox() -> None:
    c = _doc_citation()
    assert c.source_type == "document"
    assert c.bbox == (142.5, 320.1, 388.7, 342.3)
    assert c.page_or_section == 1


def test_guideline_citation_with_section() -> None:
    c = Citation(
        source_type="guideline",
        source_id="ada_2025_chunk_42",
        page_or_section="Section 6: Glycemic Targets",
        field_or_chunk_id="chunk_42",
        claim="ADA recommends A1C goal <7%",
        quote_or_value="A1C goal of <7% for most non-pregnant adults",
    )
    assert c.source_type == "guideline"
    assert c.bbox is None
    assert c.page_or_section == "Section 6: Glycemic Targets"


def test_document_source_requires_bbox() -> None:
    with pytest.raises(ValidationError, match="bbox is required when source_type='document'"):
        _doc_citation(bbox=None)


def test_fhir_source_rejects_bbox() -> None:
    with pytest.raises(ValidationError, match="bbox must be null when source_type='fhir'"):
        _fhir_citation(bbox=(0.0, 0.0, 1.0, 1.0))


def test_guideline_source_rejects_bbox() -> None:
    with pytest.raises(ValidationError, match="bbox must be null when source_type='guideline'"):
        Citation(
            source_type="guideline",
            source_id="chunk-1",
            field_or_chunk_id="chunk-1",
            claim="claim",
            quote_or_value="quote",
            bbox=(0.0, 0.0, 1.0, 1.0),
        )


def test_invalid_source_type_rejected() -> None:
    with pytest.raises(ValidationError):
        _fhir_citation(source_type="invented")


def test_empty_source_id_rejected() -> None:
    with pytest.raises(ValidationError):
        _fhir_citation(source_id="")


def test_empty_field_or_chunk_id_rejected() -> None:
    with pytest.raises(ValidationError):
        _fhir_citation(field_or_chunk_id="")


def test_empty_claim_rejected() -> None:
    with pytest.raises(ValidationError):
        _fhir_citation(claim="")


def test_empty_quote_or_value_rejected() -> None:
    with pytest.raises(ValidationError):
        _fhir_citation(quote_or_value="")


def test_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        _fhir_citation(unexpected_field="oops")


def test_frozen_immutable() -> None:
    c = _fhir_citation()
    with pytest.raises(ValidationError):
        c.source_id = "different-id"  # type: ignore[misc]
