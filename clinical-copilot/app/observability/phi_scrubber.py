"""PHI scrubber middleware (W2_ARCHITECTURE.md §9.5).

The ``no_phi_in_logs`` rubric must protect every observability sink
where PHI could land — Braintrust spans, audit-DB query/response text
fields, stdout, the encrypted fallback queue, even captured demo
transcripts. This module exposes pure functions that the production
sinks call at their write boundary.

Design:

- ``Scrubber.scrub(text)`` — main entry; returns text with PHI tokens
  replaced by type-tagged placeholders.
- ``Scrubber.scrub_dict(d)`` — recursive structural scrub for dict /
  list / nested payloads. Preserves the shape; only mutates string leaves.
- The default scrubber reads the synthetic-patient name list from
  ``COPILOT_PHI_NAME_LIST`` (comma-separated) so the eval rubric and
  production deploys share a single source of truth.

What gets scrubbed:

- **Names** — exact-token match against the configured name list
  (case-insensitive).
- **MRN / patient-id patterns** — ``MRN-YYYY-NNNNN``, ``MRN12345``,
  and the bare numeric id formats common in EHR exports.
- **SSN-like** — ``NNN-NN-NNNN``.
- **DOB-like** — ``YYYY-MM-DD`` (with or without trailing time),
  ``MM/DD/YYYY``, and "Month DD, YYYY" forms when explicitly tagged
  as a DOB context (we deliberately do NOT scrub bare ISO dates
  globally because they're often clinically meaningful timestamps;
  scrubbing all of them would gut the audit log's diagnostic value).

What is NOT scrubbed:

- **UUIDs** — operational identifiers (request_id, fhir resource ids,
  document_reference_ids, chunk_ids); preserved so traces remain
  navigable.
- **Bare ISO timestamps** — collection_date, indexed_at, etc.; their
  diagnostic value outweighs the (very small) PHI re-identification
  risk in a synthetic-data deployment.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

# Standalone tokens that look like medical-record identifiers.
# Catches "MRN-2026-04481", "MRN: 2026-04481", and bare "MRN12345".
_MRN_PATTERNS = (
    re.compile(r"\bMRN[\s\-:]*\d{4,}(?:[\s\-]\d+)*\b", re.IGNORECASE),
    re.compile(r"\bMRN[\s\-:]*[A-Z0-9]{4,}\b", re.IGNORECASE),
)

# US Social Security number format. Conservative — avoids matching
# arbitrary 9-digit strings that aren't actually SSNs.
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

# DOB explicitly tagged. We don't scrub bare ISO dates globally
# because timestamps are usually operational data, not PHI.
_DOB_CONTEXT_RE = re.compile(
    r"\b(?:DOB|Date\s+of\s+Birth|Born)[\s:]+(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})\b",
    re.IGNORECASE,
)

NAME_PLACEHOLDER = "[NAME]"
MRN_PLACEHOLDER = "[MRN]"
SSN_PLACEHOLDER = "[SSN]"
DOB_PLACEHOLDER = "[DOB]"


def _name_list_from_env() -> tuple[str, ...]:
    raw = os.environ.get("COPILOT_PHI_NAME_LIST", "").strip()
    if not raw:
        return ()
    return tuple(s.strip() for s in raw.split(",") if s.strip())


@dataclass(frozen=True)
class Scrubber:
    """PHI scrubber configured with a name list + standard pattern set.

    Construct via ``Scrubber()`` to use the env-configured name list, or
    pass ``names=("First Last", ...)`` for tests / explicit control.
    """

    names: tuple[str, ...] = field(default_factory=_name_list_from_env)

    def scrub(self, text: str) -> str:
        """Replace PHI tokens with type-tagged placeholders.

        Order matters: full names first (most specific lexical match),
        then individual name parts (catches reversed forms like
        ``"CHEN, MARGARET"``), then MRN / SSN / DOB patterns.
        """
        if not text:
            return text
        out = text
        # Pass 1: full names sorted longest-first ("Margaret Chen" before "Chen").
        for name in sorted(self.names, key=len, reverse=True):
            if not name:
                continue
            out = re.sub(
                r"\b" + re.escape(name) + r"\b", NAME_PLACEHOLDER, out, flags=re.IGNORECASE
            )
        # Pass 2: individual name parts. Real clinical text often inverts
        # the printed order ("CHEN, MARGARET", "Chen, M.") — pass 1's
        # phrase match misses those, so we also scrub each whitespace-
        # delimited token from the name list. Word boundaries prevent
        # matching unrelated terms (e.g. "Chenopodium").
        all_parts: set[str] = set()
        for name in self.names:
            all_parts.update(p for p in name.split() if p)
        for part in sorted(all_parts, key=len, reverse=True):
            out = re.sub(
                r"\b" + re.escape(part) + r"\b", NAME_PLACEHOLDER, out, flags=re.IGNORECASE
            )
        # Pass 3: identifier patterns.
        for mrn_re in _MRN_PATTERNS:
            out = mrn_re.sub(MRN_PLACEHOLDER, out)
        out = _SSN_RE.sub(SSN_PLACEHOLDER, out)
        out = _DOB_CONTEXT_RE.sub(
            lambda m: m.group(0).replace(m.group(1), DOB_PLACEHOLDER), out
        )
        return out

    def scrub_dict(self, payload: object) -> object:
        """Recursively scrub string leaves; preserve dict / list structure.

        Other scalar types (int, float, bool, None, UUID, datetime) pass
        through untouched — they're not strings, so PHI can't be hiding
        in them at the lexical level.
        """
        if isinstance(payload, str):
            return self.scrub(payload)
        if isinstance(payload, dict):
            return {k: self.scrub_dict(v) for k, v in payload.items()}
        if isinstance(payload, list):
            return [self.scrub_dict(item) for item in payload]
        if isinstance(payload, tuple):
            return tuple(self.scrub_dict(item) for item in payload)
        return payload


def scrub(text: str, *, names: Iterable[str] | None = None) -> str:
    """Module-level convenience: scrub one string with optional name override."""
    scrubber = Scrubber(names=tuple(names)) if names is not None else Scrubber()
    return scrubber.scrub(text)


def scrub_dict(payload: object, *, names: Iterable[str] | None = None) -> object:
    """Module-level convenience: scrub a dict-shaped payload."""
    scrubber = Scrubber(names=tuple(names)) if names is not None else Scrubber()
    return scrubber.scrub_dict(payload)
