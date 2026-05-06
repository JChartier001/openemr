"""Tests for the embedded OpenEMR document binary bridge client."""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from app.main import _append_openemr_session_gap, _should_suppress_document_extraction_gap
from app.tools.attach_and_extract import (
    DocumentUnavailableError,
    _fetch_openemr_session_document_binary,
)


@pytest.mark.asyncio
async def test_session_document_binary_422_raises_document_unavailable() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"error": "document_unavailable"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(DocumentUnavailableError):
            await _fetch_openemr_session_document_binary(
                patient_uuid=uuid4(),
                document_reference_id=str(uuid4()),
                url="https://openemr.example/interface/copilot/document_binary.php",
                secret="secret",
                http_client=http,
            )


def test_openemr_session_gap_maps_and_dedupes_missing_document_file() -> None:
    payload: dict[str, object] = {}

    _append_openemr_session_gap(
        payload,
        section="document_extraction",
        reason="attach_and_extract:DocumentUnavailableError",
    )
    _append_openemr_session_gap(
        payload,
        section="document_extraction",
        reason="attach_and_extract:DocumentUnavailableError",
    )

    assert payload["gaps"] == [
        {
            "section": "document_extraction",
            "reason": "uploaded document file is unavailable; re-upload the document",
        }
    ]


def test_missing_document_binary_is_optional_for_pre_visit_brief() -> None:
    assert _should_suppress_document_extraction_gap(
        query="Give me a pre-visit brief",
        exc=DocumentUnavailableError("OpenEMR document file is unavailable"),
    )


def test_missing_document_binary_is_reported_for_direct_document_question() -> None:
    assert not _should_suppress_document_extraction_gap(
        query="What does the latest lab report say?",
        exc=DocumentUnavailableError("OpenEMR document file is unavailable"),
    )
