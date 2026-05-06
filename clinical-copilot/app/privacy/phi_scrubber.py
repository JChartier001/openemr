"""Best-effort PHI scrubbing for logs and external observability."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_MRN_RE = re.compile(r"\b(MRN|medical record(?: number)?|patient id)\s*[:#]?\s*[A-Z0-9-]+\b", re.I)
_DOB_RE = re.compile(
    r"\b(DOB|date of birth)\s*[:#]?\s*(?:\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2})\b",
    re.I,
)
_DEFAULT_SYNTHETIC_NAMES = (
    "Maria Garcia",
    "Luis Hernandez",
    "John Doe",
    "Jane Doe",
    "Alice Smith",
    "Bob Jones",
)
_CONFIGURED_SYNTHETIC_NAMES: tuple[str, ...] = ()


def configure_phi_scrubber(*, name_list: str | Sequence[str] | None = None) -> None:
    global _CONFIGURED_SYNTHETIC_NAMES
    if name_list is None:
        _CONFIGURED_SYNTHETIC_NAMES = ()
    elif isinstance(name_list, str):
        _CONFIGURED_SYNTHETIC_NAMES = tuple(
            name.strip() for name in name_list.split(",") if name.strip()
        )
    else:
        _CONFIGURED_SYNTHETIC_NAMES = tuple(
            str(name).strip() for name in name_list if str(name).strip()
        )


def scrub_phi(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_phi_text(value)
    if isinstance(value, Mapping):
        return {key: scrub_phi(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(scrub_phi(item) for item in value)
    if isinstance(value, list):
        return [scrub_phi(item) for item in value]
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return [scrub_phi(item) for item in value]
    return value


def scrub_phi_text(text: str | None) -> str | None:
    if text is None:
        return None
    scrubbed = _EMAIL_RE.sub("[redacted-email]", text)
    scrubbed = _PHONE_RE.sub("[redacted-phone]", scrubbed)
    scrubbed = _SSN_RE.sub("[redacted-ssn]", scrubbed)
    scrubbed = _MRN_RE.sub(lambda match: f"{match.group(1)}: [redacted-id]", scrubbed)
    scrubbed = _DOB_RE.sub(lambda match: f"{match.group(1)}: [redacted-date]", scrubbed)
    return _synthetic_name_pattern().sub("[redacted-name]", scrubbed)


def _synthetic_name_pattern() -> re.Pattern[str]:
    configured = tuple(
        name.strip() for name in os.getenv("COPILOT_PHI_NAME_LIST", "").split(",") if name.strip()
    )
    names = _DEFAULT_SYNTHETIC_NAMES + _CONFIGURED_SYNTHETIC_NAMES + configured
    pattern = "|".join(re.escape(name) for name in names)
    return re.compile(rf"\b({pattern})\b", re.I)
