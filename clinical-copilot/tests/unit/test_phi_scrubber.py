"""Unit tests for the PHI scrubber middleware."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest

from app.observability.phi_scrubber import (
    DOB_PLACEHOLDER,
    MRN_PLACEHOLDER,
    NAME_PLACEHOLDER,
    SSN_PLACEHOLDER,
    Scrubber,
    scrub,
    scrub_dict,
)

NAMES = ("Margaret Chen", "David Whitaker", "Maria Reyes")


# -- Names ------------------------------------------------------------------


def test_scrub_replaces_full_name() -> None:
    s = Scrubber(names=NAMES)
    assert s.scrub("Patient Margaret Chen has an appointment.") == (
        "Patient [NAME] has an appointment."
    )


def test_scrub_is_case_insensitive() -> None:
    s = Scrubber(names=NAMES)
    assert NAME_PLACEHOLDER in s.scrub("margaret chen called")
    assert NAME_PLACEHOLDER in s.scrub("MARGARET CHEN called")


def test_scrub_word_bounded_does_not_match_substring() -> None:
    """A name list entry shouldn't match a substring of an unrelated word."""
    s = Scrubber(names=("Lee",))
    # "Annoyingly" contains "lee" as a substring but shouldn't match.
    assert s.scrub("Patient flees from clinic.") == "Patient flees from clinic."
    # Standalone "Lee" should match.
    assert s.scrub("Donna Lee saw the patient.") == "Donna [NAME] saw the patient."


def test_scrub_longer_name_replaced_before_shorter() -> None:
    """If 'Margaret Chen' AND 'Chen' are in the name list, the full name
    must be replaced first so we don't end up with '[NAME] Chen' from a
    partial match."""
    s = Scrubber(names=("Chen", "Margaret Chen"))
    assert s.scrub("Margaret Chen has labs.") == "[NAME] has labs."


def test_scrub_handles_multiple_occurrences() -> None:
    s = Scrubber(names=NAMES)
    out = s.scrub("Margaret Chen and Margaret Chen are siblings.")
    assert out.count(NAME_PLACEHOLDER) == 2


def test_scrub_preserves_text_with_no_phi() -> None:
    s = Scrubber(names=NAMES)
    assert s.scrub("Lab returned a normal HbA1c result.") == (
        "Lab returned a normal HbA1c result."
    )


def test_scrub_empty_string_returns_empty() -> None:
    s = Scrubber(names=NAMES)
    assert s.scrub("") == ""


def test_scrub_with_empty_name_list_still_scrubs_identifiers() -> None:
    """Even without a name list, MRN / SSN / DOB patterns must scrub."""
    s = Scrubber(names=())
    assert MRN_PLACEHOLDER in s.scrub("Patient MRN-2026-04481 has labs.")
    assert SSN_PLACEHOLDER in s.scrub("SSN 123-45-6789 on file.")


# -- MRN --------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "MRN-2026-04481",
        "MRN12345",
        "MRN: 99999",
        "mrn-2026-04481",  # case-insensitive
    ],
)
def test_scrub_replaces_mrn_patterns(raw: str) -> None:
    s = Scrubber(names=())
    assert MRN_PLACEHOLDER in s.scrub(f"Patient with {raw} arrived.")


def test_scrub_does_not_blanket_replace_unrelated_numbers() -> None:
    """Random 4+ digit numbers without an MRN tag should NOT be scrubbed —
    they're often lab values, vital signs, or operational counters."""
    s = Scrubber(names=())
    text = "A1C 8.4, LDL 158, BP 140/90."
    assert s.scrub(text) == text  # unchanged


# -- SSN --------------------------------------------------------------------


def test_scrub_replaces_ssn_pattern() -> None:
    s = Scrubber(names=())
    assert s.scrub("SSN: 123-45-6789") == f"SSN: {SSN_PLACEHOLDER}"


def test_scrub_does_not_match_arbitrary_dashed_numbers() -> None:
    """Phone numbers / accession numbers with different shapes shouldn't
    false-match the SSN pattern."""
    s = Scrubber(names=())
    text = "Lab accession: 12-345-67890"  # different shape from NNN-NN-NNNN
    assert SSN_PLACEHOLDER not in s.scrub(text)


# -- DOB --------------------------------------------------------------------


def test_scrub_replaces_dob_when_explicitly_tagged() -> None:
    s = Scrubber(names=())
    out = s.scrub("DOB: 1967-08-14, weight 65 kg")
    assert DOB_PLACEHOLDER in out
    assert "1967-08-14" not in out


def test_scrub_replaces_date_of_birth_label() -> None:
    s = Scrubber(names=())
    out = s.scrub("Date of Birth: 08/14/1967")
    assert DOB_PLACEHOLDER in out
    assert "08/14/1967" not in out


def test_scrub_preserves_bare_iso_dates_without_dob_context() -> None:
    """Operational dates (collection_date, indexed_at) should NOT be
    scrubbed because their diagnostic value outweighs the very small
    re-identification risk in a synthetic-data deployment."""
    s = Scrubber(names=())
    text = "Collected 2026-04-22; reported 2026-04-23 09:05 PT."
    assert s.scrub(text) == text


# -- Operational identifiers (UUIDs, timestamps) ----------------------------


def test_scrub_preserves_uuids() -> None:
    s = Scrubber(names=NAMES)
    request_id = str(uuid4())
    text = f"request_id={request_id}"
    assert s.scrub(text) == text  # UUIDs are operational, not PHI


def test_scrub_preserves_timestamps() -> None:
    s = Scrubber(names=NAMES)
    now = datetime(2026, 5, 4, 14, 0, 0).isoformat()
    text = f"event at {now}"
    assert s.scrub(text) == text


# -- Recursive dict scrub ---------------------------------------------------


def test_scrub_dict_walks_nested_strings() -> None:
    s = Scrubber(names=NAMES)
    payload = {
        "request_id": "req-123",
        "patient": {"name": "Margaret Chen", "mrn": "MRN-2026-04481"},
        "notes": ["Margaret Chen returned", "follow-up next week"],
    }
    out = s.scrub_dict(payload)
    assert isinstance(out, dict)
    assert out["patient"]["name"] == NAME_PLACEHOLDER
    assert out["patient"]["mrn"] == MRN_PLACEHOLDER
    assert NAME_PLACEHOLDER in out["notes"][0]
    assert out["notes"][1] == "follow-up next week"
    assert out["request_id"] == "req-123"  # unchanged (not PHI)


def test_scrub_dict_preserves_non_string_scalars() -> None:
    s = Scrubber(names=NAMES)
    payload = {
        "count": 42,
        "rate": 0.95,
        "active": True,
        "missing": None,
    }
    out = s.scrub_dict(payload)
    assert out == payload


def test_scrub_dict_handles_tuples() -> None:
    s = Scrubber(names=NAMES)
    payload = ("Margaret Chen", "Lab visit")
    out = s.scrub_dict(payload)
    assert isinstance(out, tuple)
    assert out[0] == NAME_PLACEHOLDER
    assert out[1] == "Lab visit"


def test_scrub_dict_deeply_nested_structure() -> None:
    s = Scrubber(names=("Bob",))
    payload = {
        "spans": [
            {"input": {"messages": [{"role": "user", "content": "Bob has a fever."}]}},
        ]
    }
    out = s.scrub_dict(payload)
    msg = out["spans"][0]["input"]["messages"][0]["content"]
    assert msg == "[NAME] has a fever."


# -- Module-level convenience APIs ------------------------------------------


def test_module_level_scrub_uses_explicit_names() -> None:
    out = scrub("Bob arrived.", names=("Bob",))
    assert out == "[NAME] arrived."


def test_module_level_scrub_dict_uses_explicit_names() -> None:
    out = scrub_dict({"text": "Bob arrived."}, names=("Bob",))
    assert out == {"text": "[NAME] arrived."}


def test_env_var_supplies_name_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_PHI_NAME_LIST", "Alice Smith,Bob Jones")
    s = Scrubber()
    assert "[NAME]" in s.scrub("Alice Smith and Bob Jones met.")


def test_env_var_handles_extra_whitespace_and_empty_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COPILOT_PHI_NAME_LIST", "  Alice ,, Bob  ,")
    s = Scrubber()
    assert "[NAME]" in s.scrub("Alice arrived.")
    assert "[NAME]" in s.scrub("Bob arrived.")


def test_no_env_var_yields_empty_name_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COPILOT_PHI_NAME_LIST", raising=False)
    s = Scrubber()
    # Without names, scrubbing a name leaves it intact.
    assert s.scrub("Bob arrived.") == "Bob arrived."
    # But identifier patterns still scrub.
    assert MRN_PLACEHOLDER in s.scrub("MRN-12345")
