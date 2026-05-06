"""Week 2 guideline retrieval smoke eval."""

from __future__ import annotations

import pytest

from app.rag.retriever import retrieve_guideline_evidence
from eval.rubrics import citation_present, factually_consistent

pytestmark = [pytest.mark.eval, pytest.mark.eval_data_accuracy]


async def test_guideline_retrieval_returns_source_metadata_and_citation() -> None:
    evidence = await retrieve_guideline_evidence(
        query="diabetes A1C diagnosis criteria",
        corpus_path="rag/corpus/guidelines.jsonl",
        limit=2,
    )

    assert evidence
    assert evidence[0]["source_name"] == "ADA Standards of Care"
    assert citation_present(evidence)
    assert factually_consistent(evidence[0]["chunk_text"], ("A1C", "criteria"))
