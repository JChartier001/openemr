"""PHI scrubber coverage for logs and eval artifacts."""

from __future__ import annotations

from uuid import UUID

from app.audit.models import AuditEvent, EventType
from app.privacy.phi_scrubber import configure_phi_scrubber, scrub_phi, scrub_phi_text


def test_scrub_phi_text_redacts_common_identifiers() -> None:
    text = (
        "Maria Garcia DOB: 1970-01-02 MRN 12345 "
        "email maria@example.com phone 555-123-4567 ssn 111-22-3333"
    )

    scrubbed = scrub_phi_text(text)

    assert scrubbed is not None
    assert "Maria Garcia" not in scrubbed
    assert "1970-01-02" not in scrubbed
    assert "12345" not in scrubbed
    assert "maria@example.com" not in scrubbed
    assert "555-123-4567" not in scrubbed
    assert "111-22-3333" not in scrubbed


def test_scrub_phi_recurses_through_eval_artifacts() -> None:
    artifact = {
        "input": {"query": "Maria Garcia can be reached at 555-123-4567"},
        "outputs": ["DOB: 1970-01-02"],
    }

    scrubbed = scrub_phi(artifact)

    assert scrubbed["input"]["query"] == "[redacted-name] can be reached at [redacted-phone]"
    assert scrubbed["outputs"] == ["DOB: [redacted-date]"]


def test_configured_name_list_is_redacted() -> None:
    configure_phi_scrubber(name_list="Alessandra Ward, Alva Moen")
    try:
        assert scrub_phi_text("Alessandra Ward called Alva Moen") == (
            "[redacted-name] called [redacted-name]"
        )
    finally:
        configure_phi_scrubber(name_list=None)


def test_audit_event_scrubs_free_text_for_db_params() -> None:
    event = AuditEvent(
        request_id=UUID("11111111-1111-1111-1111-111111111111"),
        event_type=EventType.REQUEST_COMPLETED,
        physician_id=6,
        query_text="What about Maria Garcia?",
        response_text="Maria Garcia DOB: 1970-01-02",
        failure_reason="MRN 12345",
    )

    params = event.to_db_params()

    assert params["query_text"] == "What about [redacted-name]?"
    assert params["response_text"] == "[redacted-name] DOB: [redacted-date]"
    assert params["failure_reason"] == "MRN: [redacted-id]"
