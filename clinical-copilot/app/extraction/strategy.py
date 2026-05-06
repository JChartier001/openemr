"""Extraction strategy identifiers."""

from __future__ import annotations

from typing import Literal

DocType = Literal["lab_pdf", "intake_form"]


def strategy_version(*, configured: str, model: str | None) -> str:
    suffix = (model or "offline").replace("/", "_").replace(":", "_")
    return f"{configured}:{suffix}"
