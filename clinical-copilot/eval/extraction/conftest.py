"""Shared helpers for extraction eval cases.

Builds the mock chat models / FHIR clients / Postgres pools used by the
fixture-driven cases so each test file can stay focused on the assertions.

Env-loading: when ``COPILOT_EVAL_LIVE_VLM=1`` is set, this conftest also
loads the dev compose env file (``docker/development-easy/.env``) into
the process environment so the live-VLM tests can reach
``COPILOT_LLM_API_KEY`` without the user having to source the file.
"""

from __future__ import annotations

import io
import os
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from PIL import Image

from app.extraction.ocr_check import OCRWord
from app.schemas.citation import Citation
from app.schemas.intake import Allergy, Demographics, FamilyHistoryItem, Medication
from app.schemas.lab import LabResult

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LAB_FIXTURES = FIXTURES / "lab-results"
INTAKE_FIXTURES = FIXTURES / "intake-forms"

# Stable identities used across the eval suite. Match eval/fixtures/patients.yaml.
PANEL_PATIENT_ID = "a1a5e99e-d878-44c4-af84-202852020ba4"


# -- Live-VLM env loading -----------------------------------------------------

_DEV_ENV_FILE = (
    Path(__file__).resolve().parents[3]
    / "docker"
    / "development-easy"
    / ".env"
)


def _load_dev_env_if_live_vlm() -> None:
    """Populate process env from docker/development-easy/.env when the user
    opts into live-VLM mode. No-op otherwise — keeps unit-test runs
    isolated from compose secrets."""
    if os.environ.get("COPILOT_EVAL_LIVE_VLM") != "1":
        return
    if not _DEV_ENV_FILE.exists():
        return
    for raw_line in _DEV_ENV_FILE.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        # Don't clobber values the user explicitly exported.
        os.environ.setdefault(key, value)


_load_dev_env_if_live_vlm()


def png_bytes(width: int = 200, height: int = 100) -> bytes:
    """Throwaway PNG payload — the mocked FHIR Binary fetch returns this
    in place of the real fixture bytes when we don't actually need to OCR."""
    img = Image.new("RGB", (width, height), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def doc_citation(
    *, source_id: str, field_id: str, quote: str, claim: str = ""
) -> Citation:
    return Citation(
        source_type="document",
        source_id=source_id,
        page_or_section=1,
        field_or_chunk_id=field_id,
        claim=claim or f"Value: {quote}",
        quote_or_value=quote,
        bbox=(100.0, 100.0, 300.0, 130.0),
    )


def lab_result(
    *,
    source_id: str,
    test_name: str,
    value: float | str,
    unit: str | None = "mg/dL",
    abnormal_flag: str | None = "H",
    confidence: float = 0.95,
    quote: str | None = None,
) -> LabResult:
    return LabResult(
        test_name=test_name,
        value=value,
        unit=unit,
        reference_range="<7.0",
        collection_date=date(2026, 4, 22),
        abnormal_flag=abnormal_flag,  # type: ignore[arg-type]
        confidence=confidence,
        citation=doc_citation(
            source_id=source_id,
            field_id=f"results[{test_name}]",
            quote=quote or f"{test_name} {value}",
            claim=f"{test_name} {value} {unit or ''}".strip(),
        ),
    )


def mock_chat_returning(output: Any) -> MagicMock:
    """Mock chat where with_structured_output(...).ainvoke() returns `output`."""
    structured = MagicMock()
    structured.ainvoke = AsyncMock(return_value=output)
    chat = MagicMock()
    chat.with_structured_output = MagicMock(return_value=structured)
    chat.model = "gpt-5.2"
    return chat


def mock_fhir_client(
    *, source_id: str, subject_uuid: str = PANEL_PATIENT_ID, body: bytes | None = None
) -> MagicMock:
    fhir = MagicMock()
    fhir.read = AsyncMock(
        return_value={
            "resourceType": "DocumentReference",
            "id": source_id,
            "subject": {"reference": f"Patient/{subject_uuid}"},
        }
    )
    fhir.get_binary = AsyncMock(return_value=(body or png_bytes(), "image/png"))
    return fhir


def mock_pool() -> MagicMock:
    """Postgres pool whose find_current returns None (no cache hit) and
    whose execute is a no-op."""
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=None)
    conn.execute = AsyncMock(return_value="UPDATE 0")
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=transaction)
    pool_acquire = MagicMock()
    pool_acquire.__aenter__ = AsyncMock(return_value=conn)
    pool_acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=pool_acquire)
    return pool


def fake_ocr_words_for_quotes(quotes: list[str]) -> dict[int, list[OCRWord]]:
    """Build a fake OCR result containing each quote as one word at a
    bbox that's contained within the shared (100,100,300,130) document
    citation rectangle used by ``doc_citation``."""
    return {
        1: [
            OCRWord(text=q, confidence=0.95, bbox=(105.0, 105.0, 295.0, 125.0))
            for q in quotes
        ]
    }


def empty_demographics(source_id: str) -> Demographics:
    return Demographics(
        name=None,
        date_of_birth=None,
        sex="unknown",
        citation=doc_citation(
            source_id=source_id, field_id="demographics", quote="header"
        ),
    )


def medication(*, source_id: str, name: str) -> Medication:
    return Medication(
        name=name,
        dose="10 mg",
        frequency="PO daily",
        citation=doc_citation(source_id=source_id, field_id=f"meds[{name}]", quote=name),
    )


def allergy(*, source_id: str, substance: str) -> Allergy:
    return Allergy(
        substance=substance,
        reaction="Hives",
        citation=doc_citation(
            source_id=source_id, field_id=f"allergies[{substance}]", quote=substance
        ),
    )


def family_history_item(*, source_id: str, relation: str, condition: str) -> FamilyHistoryItem:
    return FamilyHistoryItem(
        relation=relation,
        condition=condition,
        citation=doc_citation(
            source_id=source_id,
            field_id=f"family_history[{relation}]",
            quote=relation,
        ),
    )
