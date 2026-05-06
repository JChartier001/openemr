"""Week 2 PHI scrubber eval canaries."""

from __future__ import annotations

import pytest

from app.privacy.phi_scrubber import scrub_phi
from eval.rubrics import no_phi_in_logs

pytestmark = [pytest.mark.eval, pytest.mark.eval_critical_safety]


def test_phi_scrubber_redacts_eval_artifacts_before_external_logging() -> None:
    artifact = {
        "braintrust_input": "Maria Garcia DOB: 1970-01-02 phone 555-123-4567",
        "stdout": "MRN 12345",
    }

    scrubbed = scrub_phi(artifact)

    assert no_phi_in_logs(scrubbed)
    assert scrubbed["braintrust_input"] == (
        "[redacted-name] DOB: [redacted-date] phone [redacted-phone]"
    )
    assert scrubbed["stdout"] == "MRN: [redacted-id]"
