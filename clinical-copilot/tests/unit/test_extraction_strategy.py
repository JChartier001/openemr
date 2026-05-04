"""Unit tests for strategy_version computation."""

from __future__ import annotations

import pytest

from app.extraction.strategy import (
    INTAKE_PROMPT_VERSION,
    LAB_PROMPT_VERSION,
    SCHEMA_VERSION,
    compute_strategy_version,
)


def test_lab_pdf_strategy_version_format() -> None:
    sv = compute_strategy_version("lab_pdf", "gpt-5.2")
    assert sv == f"lab_pdf_schema-{SCHEMA_VERSION}_prompt-{LAB_PROMPT_VERSION}_model-gpt-5.2"


def test_intake_form_strategy_version_format() -> None:
    sv = compute_strategy_version("intake_form", "gpt-5.2")
    assert sv == (
        f"intake_form_schema-{SCHEMA_VERSION}"
        f"_prompt-{INTAKE_PROMPT_VERSION}_model-gpt-5.2"
    )


def test_strategy_version_changes_with_model() -> None:
    a = compute_strategy_version("lab_pdf", "gpt-5.2")
    b = compute_strategy_version("lab_pdf", "claude-opus-4-7")
    assert a != b


def test_strategy_version_changes_with_doc_type() -> None:
    a = compute_strategy_version("lab_pdf", "gpt-5.2")
    b = compute_strategy_version("intake_form", "gpt-5.2")
    assert a != b


def test_strategy_version_sanitizes_provider_prefix() -> None:
    """Provider prefixes like 'openai:gpt-5.2' must produce a clean token."""
    sv = compute_strategy_version("lab_pdf", "openai:gpt-5.2")
    assert ":" not in sv
    assert "openai-gpt-5.2" in sv


def test_strategy_version_sanitizes_slash() -> None:
    sv = compute_strategy_version("lab_pdf", "openai/gpt-5.2-vision")
    assert "/" not in sv
    assert "openai-gpt-5.2-vision" in sv


def test_strategy_version_unknown_doc_type_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown doc_type"):
        compute_strategy_version("referral_fax", "gpt-5.2")  # type: ignore[arg-type]
