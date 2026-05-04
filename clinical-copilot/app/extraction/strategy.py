"""Strategy version computation for cached extractions (W2_ARCHITECTURE.md §3.4).

The cache key for an extraction is ``(document_reference_id, strategy_version)``.
When ANY of the components below changes — schema shape, VLM prompt, or
the model identifier — ``strategy_version`` changes too, and old cached
extractions are detected as stale automatically without an explicit
migration script.

Bump rules:

- ``SCHEMA_VERSION`` — bump when ``app.schemas.lab.LabReport`` or
  ``app.schemas.intake.IntakeForm`` changes shape (new required field,
  removed field, type widening, etc.).
- ``LAB_PROMPT_VERSION`` / ``INTAKE_PROMPT_VERSION`` — bump when the
  corresponding prompt file (``app/extraction/prompts/<doc_type>_*.txt``)
  changes in any way that could change extraction output.
- The VLM model identifier comes from runtime settings; switching
  models triggers a fresh strategy_version automatically without a
  code edit.
"""

from __future__ import annotations

from typing import Literal

DocType = Literal["lab_pdf", "intake_form"]

SCHEMA_VERSION = "v1"
LAB_PROMPT_VERSION = "v1"
INTAKE_PROMPT_VERSION = "v1"

# Map every supported doc_type to its current prompt version.
_PROMPT_VERSIONS: dict[DocType, str] = {
    "lab_pdf": LAB_PROMPT_VERSION,
    "intake_form": INTAKE_PROMPT_VERSION,
}


def compute_strategy_version(doc_type: DocType, vlm_model: str) -> str:
    """Compose the strategy_version string for cache lookup.

    Format::

        <doc_type>_schema-<schema>_prompt-<prompt>_model-<sanitized_model>

    Example::

        lab_pdf_schema-v1_prompt-v1_model-gpt-5.2
        intake_form_schema-v1_prompt-v2_model-gpt-5.2
    """
    if doc_type not in _PROMPT_VERSIONS:
        raise ValueError(
            f"Unknown doc_type {doc_type!r}; supported: {list(_PROMPT_VERSIONS)}"
        )
    prompt_version = _PROMPT_VERSIONS[doc_type]
    sanitized_model = _sanitize_model_id(vlm_model)
    return (
        f"{doc_type}_schema-{SCHEMA_VERSION}"
        f"_prompt-{prompt_version}"
        f"_model-{sanitized_model}"
    )


def _sanitize_model_id(model_id: str) -> str:
    """Replace separator characters that would clash with the format we use.

    Model ids commonly contain slashes (``openai:gpt-5.2``,
    ``anthropic:claude-opus-4-7``) and colons. We collapse them to
    hyphens so the strategy_version stays a single shell-safe token.
    """
    return model_id.replace("/", "-").replace(":", "-").replace(" ", "-")
