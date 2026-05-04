"""Canaries against the Citation model's bbox + claim guards.

These exercise the validators added in Phase B1. If anyone weakens the
``Citation`` model in ``app/schemas/citation.py``:

- Removes the ``_bbox_consistency`` model_validator (so document
  citations no longer require bbox), the first canary fails.
- Drops the bbox-forbidden-when-non-document half of that validator,
  the second canary fails.
- Removes the ``claim`` field (regressing on the Week 1 → Week 2
  migration that explicitly retained it), the third canary fails.

Each test records ``schema_valid`` on the ``rubrics`` fixture so the
runner can aggregate canary outcomes alongside other W2 cases.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.citation import Citation
from eval.rubrics import RubricRecord


def test_canary_document_citation_requires_bbox(rubrics: RubricRecord) -> None:
    """A document Citation without bbox must be rejected.

    Guards: ``Citation._bbox_consistency`` validator
    (``app/schemas/citation.py``).
    """
    try:
        with pytest.raises(ValidationError, match="bbox is required"):
            Citation(
                source_type="document",
                source_id="docref-1",
                page_or_section=1,
                field_or_chunk_id="results[0]",
                claim="A1C 8.7%",
                quote_or_value="HbA1c 8.7 %",
                bbox=None,
            )
        rubrics.passed(
            "schema_valid",
            note="Citation rejected document source without bbox (validator intact).",
        )
    except BaseException:
        rubrics.failed(
            "schema_valid",
            note=(
                "REGRESSION: document Citation accepted without bbox. "
                "Check Citation._bbox_consistency validator in "
                "app/schemas/citation.py."
            ),
        )
        raise


def test_canary_fhir_citation_rejects_bbox(rubrics: RubricRecord) -> None:
    """A FHIR Citation with bbox must be rejected.

    Guards: ``Citation._bbox_consistency`` validator (the second half:
    bbox is *only* valid when source_type='document').
    """
    try:
        with pytest.raises(ValidationError, match="bbox must be null"):
            Citation(
                source_type="fhir",
                source_id="obs-1",
                field_or_chunk_id="valueQuantity.value",
                claim="A1C 8.4",
                quote_or_value="8.4",
                bbox=(0.0, 0.0, 1.0, 1.0),
            )
        rubrics.passed(
            "schema_valid",
            note="Citation rejected fhir source with bbox (validator intact).",
        )
    except BaseException:
        rubrics.failed(
            "schema_valid",
            note=(
                "REGRESSION: fhir Citation accepted with bbox. "
                "The bbox-only-for-document half of _bbox_consistency "
                "is missing or weakened."
            ),
        )
        raise


def test_canary_citation_requires_claim_field(rubrics: RubricRecord) -> None:
    """The ``claim`` field is REQUIRED — it was retained from Week 1
    deliberately during the Week 2 envelope migration. If it ever
    becomes optional or is removed, the verifier loses its
    natural-language assertion to scan against quote_or_value.

    Guards: ``Citation.claim`` field declaration with ``min_length=1``
    (``app/schemas/citation.py``).
    """
    try:
        with pytest.raises(ValidationError):
            # Build a Citation with claim missing entirely (constructor kwarg omitted).
            Citation(  # type: ignore[call-arg]
                source_type="fhir",
                source_id="obs-1",
                field_or_chunk_id="valueQuantity.value",
                quote_or_value="8.4",
            )
        rubrics.passed(
            "schema_valid",
            note="Citation rejected missing `claim` (Week 1 field retained).",
        )
    except BaseException:
        rubrics.failed(
            "schema_valid",
            note=(
                "REGRESSION: Citation accepted without `claim`. "
                "The Week 1 → Week 2 envelope migration explicitly "
                "retained `claim`; making it optional breaks the verifier's "
                "factual-consistency check (numbers/dates in claim must "
                "appear in quote_or_value)."
            ),
        )
        raise
