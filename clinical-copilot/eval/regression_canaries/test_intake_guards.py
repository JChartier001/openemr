"""Canaries against the IntakeForm extraction schema's strictness guards.

These exercise the strict-typing decisions made in Phase B1: closed-set
``Literal`` for sex, ``ConfigDict(extra='forbid')`` on every model, and
required minimum-length string fields.

If a future change loosens the ``Sex`` Literal to a free-text str (e.g.,
because the VLM keeps returning 'Female' instead of 'female'), the test
``test_canary_sex_literal_is_closed_set`` fails — making the regression
visible in CI rather than letting bad input slip through.
"""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from app.schemas.citation import Citation
from app.schemas.intake import Demographics, IntakeForm
from eval.rubrics import RubricRecord


def _doc_citation() -> Citation:
    return Citation(
        source_type="document",
        source_id="docref-canary",
        page_or_section=1,
        field_or_chunk_id="demographics",
        claim="canary",
        quote_or_value="canary",
        bbox=(0.0, 0.0, 100.0, 20.0),
    )


def test_canary_sex_literal_is_closed_set(rubrics: RubricRecord) -> None:
    """Demographics.sex must be one of {'male','female','other','unknown'}.

    Guards: ``Sex = Literal["male","female","other","unknown"]`` in
    ``app/schemas/intake.py``. If anyone widens this to ``str`` (or adds
    a permissive coercion), every intake form's sex value bypasses the
    normalization the VLM is prompted to perform — silent data drift.
    """
    try:
        with pytest.raises(ValidationError):
            Demographics(
                name="Test Patient",
                date_of_birth=date(1980, 1, 1),
                sex="Female",  # capitalized — must be normalized by VLM to lowercase
                citation=_doc_citation(),
            )
        rubrics.passed(
            "schema_valid",
            note="Demographics rejected non-normalized sex value 'Female'.",
        )
    except BaseException:
        rubrics.failed(
            "schema_valid",
            note=(
                "REGRESSION: Demographics accepted non-normalized sex 'Female'. "
                "The Sex Literal in app/schemas/intake.py has been weakened — "
                "VLM normalization is no longer enforced at the schema layer."
            ),
        )
        raise


def test_canary_intake_form_extra_fields_rejected(rubrics: RubricRecord) -> None:
    """IntakeForm rejects fields not in the schema.

    Guards: ``model_config = ConfigDict(extra='forbid')`` on every
    Pydantic model in ``app/schemas/``. This is the principal protection
    against the VLM returning fields that look reasonable but aren't in
    the contract — silent extra fields would leak through unverified.
    """
    try:
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            IntakeForm(  # type: ignore[call-arg]
                patient_id="p1",
                document_reference_id="d1",
                demographics=Demographics(citation=_doc_citation()),
                chief_concern="Tired",
                chief_concern_citation=_doc_citation(),
                # Plausible-looking but not in the schema:
                insurance_carrier="BCBS",
            )
        rubrics.passed(
            "schema_valid",
            note="IntakeForm rejected extra field 'insurance_carrier' (extra='forbid' intact).",
        )
    except BaseException:
        rubrics.failed(
            "schema_valid",
            note=(
                "REGRESSION: IntakeForm accepted an extra field. "
                "ConfigDict(extra='forbid') has been weakened on IntakeForm — "
                "VLM hallucinations of plausible-looking fields will now leak "
                "through unverified."
            ),
        )
        raise
