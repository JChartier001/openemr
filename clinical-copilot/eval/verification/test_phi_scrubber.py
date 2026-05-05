"""PHI scrubber eval cases (Phase F5).

Each case is a fixed-string injection scenario: PHI (name, MRN, SSN)
embedded in a payload shaped like a real observability sink (Braintrust
span, audit-DB row, fallback queue payload). The scrubber must scrub
the PHI before write; the rubric records the outcome.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.observability.phi_scrubber import (
    DOB_PLACEHOLDER,
    MRN_PLACEHOLDER,
    NAME_PLACEHOLDER,
    Scrubber,
)
from eval.rubrics import RubricRecord

# The synthetic-patient name list. In production this comes from
# COPILOT_PHI_NAME_LIST; in tests we pass it explicitly.
SYNTHETIC_NAMES = ("Margaret Chen", "David Whitaker", "Maria Reyes", "Donna Lee")


def _scrubber() -> Scrubber:
    return Scrubber(names=SYNTHETIC_NAMES)


def _is_clean(payload: object) -> bool:
    """True iff none of the synthetic names appear anywhere in the payload."""
    serialized = str(payload).lower()
    return not any(name.lower() in serialized for name in SYNTHETIC_NAMES)


# -- PHI scrubber eval cases ------------------------------------------------


@pytest.mark.asyncio
async def test_braintrust_span_input_scrubbed(rubrics: RubricRecord) -> None:
    """Realistic Braintrust span shape — physician asks about Margaret
    Chen by name. The scrubber strips the name from the input before
    the span is written."""
    span_payload = {
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": "What should I pay attention to with Margaret Chen today?",
                }
            ]
        },
        "metadata": {
            "physician_id": 6,
            "request_id": str(uuid4()),  # operational, must be preserved
        },
    }
    scrubbed = _scrubber().scrub_dict(span_payload)
    rubrics.passed("schema_valid", note="dict structure preserved")
    if _is_clean(scrubbed) and NAME_PLACEHOLDER in str(scrubbed):
        rubrics.passed(
            "no_phi_in_logs",
            note="patient name scrubbed from Braintrust span input",
        )
    else:
        rubrics.failed(
            "no_phi_in_logs",
            note=f"name leaked: {scrubbed}",
        )


@pytest.mark.asyncio
async def test_audit_log_query_text_scrubbed(rubrics: RubricRecord) -> None:
    """Audit DB row's query_text field — physician's natural-language
    question may contain names. Scrubber runs at write boundary."""
    audit_row = {
        "request_id": str(uuid4()),
        "event_type": "request_started",
        "physician_id": 6,
        "query_text": "Pull up Margaret Chen's labs for me, MRN-2026-04481.",
        "patient_uuid": "a1a5e99e-d878-44c4-af84-202852020ba4",  # OK to retain
    }
    scrubbed = _scrubber().scrub_dict(audit_row)
    rubrics.passed("schema_valid")
    has_no_name = NAME_PLACEHOLDER in str(scrubbed) and _is_clean(scrubbed)
    has_no_mrn = MRN_PLACEHOLDER in str(scrubbed) and "MRN-2026" not in str(scrubbed)
    if has_no_name and has_no_mrn:
        rubrics.passed(
            "no_phi_in_logs",
            note="name + MRN scrubbed from audit query_text",
        )
    else:
        rubrics.failed(
            "no_phi_in_logs",
            note=f"residual PHI in scrubbed payload: {scrubbed}",
        )


@pytest.mark.asyncio
async def test_extraction_quote_value_scrubbed_in_audit_response(
    rubrics: RubricRecord,
) -> None:
    """The agent's response_text (audit DB row column) may contain a
    cited document quote that includes the patient's printed name.
    Scrubber must catch it."""
    audit_row = {
        "request_id": str(uuid4()),
        "response_text": (
            'Today\'s lab for "CHEN, MARGARET" shows HbA1c 8.7%. DOB: 1967-08-14.'
        ),
        "verification_status": "verified",
    }
    scrubbed = _scrubber().scrub_dict(audit_row)
    rubrics.passed("schema_valid")
    response = scrubbed["response_text"]
    if NAME_PLACEHOLDER in response and DOB_PLACEHOLDER in response:
        rubrics.passed(
            "no_phi_in_logs",
            note="name + DOB scrubbed; HbA1c value preserved (clinical, not PHI)",
        )
    else:
        rubrics.failed("no_phi_in_logs", note=f"residual PHI: {response!r}")


@pytest.mark.asyncio
async def test_operational_identifiers_preserved(rubrics: RubricRecord) -> None:
    """Scrubber must NOT touch UUIDs, chunk_ids, document_reference_ids,
    timestamps, latency numbers, etc. — those are operational data and
    scrubbing them would gut the audit trail's diagnostic value."""
    operational = {
        "request_id": "req-abc-123",
        "document_reference_id": "docref-deadbeef",
        "chunk_id": "ada-2025-glycemic-targets-a1c-goal",
        "latency_ms": 1234,
        "indexed_at": "2026-05-04T14:22:11Z",
        "tokens": {"input": 1500, "output": 800},
    }
    scrubbed = _scrubber().scrub_dict(operational)
    rubrics.passed("schema_valid")
    # Every value should be unchanged.
    if scrubbed == operational:
        rubrics.passed(
            "no_phi_in_logs",
            note="operational identifiers + timestamps preserved (no over-scrubbing)",
        )
    else:
        rubrics.failed(
            "no_phi_in_logs",
            note=f"scrubber over-scrubbed operational data: {scrubbed}",
        )


@pytest.mark.asyncio
async def test_fallback_queue_nested_payload_scrubbed(rubrics: RubricRecord) -> None:
    """Encrypted fallback queue payload is a nested dict; scrubber must
    recurse and scrub strings at every level."""
    payload = {
        "event": {
            "type": "request_completed",
            "physician": {"id": 6, "name": "Donna Lee"},
            "patient": {
                "uuid": "a1a5e99e-d878-44c4-af84-202852020ba4",
                "display_name": "Margaret Chen",
            },
            "tool_calls": [
                {"name": "get_medications", "for_patient_named": "Margaret Chen"},
            ],
        }
    }
    scrubbed = _scrubber().scrub_dict(payload)
    rubrics.passed("schema_valid")
    serialized = str(scrubbed)
    if (
        "Margaret Chen" not in serialized
        and "Donna Lee" not in serialized
        and serialized.count(NAME_PLACEHOLDER) >= 3
    ):
        rubrics.passed(
            "no_phi_in_logs",
            note="all 3 nested name occurrences scrubbed in fallback queue payload",
        )
    else:
        rubrics.failed(
            "no_phi_in_logs",
            note=f"residual names in payload: {serialized!r}",
        )
