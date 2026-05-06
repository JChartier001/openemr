"""Week 2 guideline retrieval tests."""

from __future__ import annotations

from typing import Any

from app.rag.retriever import (
    GuidelineChunk,
    rerank_guideline_chunks,
    retrieve_guideline_chunks,
    retrieve_guideline_evidence,
)


def test_retrieve_guideline_chunks_returns_source_metadata() -> None:
    chunks = retrieve_guideline_chunks(
        query="A1C diabetes diagnosis criteria",
        corpus_path="rag/corpus/guidelines.jsonl",
        limit=2,
    )
    assert chunks
    assert chunks[0].chunk_id == "ada-2026-a1c-diagnosis"
    assert chunks[0].source_name == "ADA Standards of Care"
    assert "A1C" in chunks[0].chunk_text


async def test_retrieve_guideline_evidence_prefers_database_chunks() -> None:
    class FakeConn:
        async def fetch(self, _query: str, _search: str, _limit: int) -> list[dict[str, Any]]:
            return [
                {
                    "chunk_id": "db-guideline",
                    "source_name": "Database Guideline",
                    "source_url": "https://example.test/guideline",
                    "guideline_year": 2026,
                    "section": "Database section",
                    "chunk_text": "Database indexed evidence text.",
                    "score": 0.75,
                }
            ]

    evidence = await retrieve_guideline_evidence(
        query="indexed evidence",
        corpus_path="rag/corpus/guidelines.jsonl",
        conn=FakeConn(),  # type: ignore[arg-type]
        limit=1,
    )

    assert evidence[0]["chunk_id"] == "db-guideline"
    assert evidence[0]["citation"]["source_type"] == "guideline"
    assert evidence[0]["reranker_used"] is True


def test_local_reranker_promotes_adjacent_query_terms() -> None:
    chunks = [
        GuidelineChunk(
            chunk_id="a",
            source_name="A",
            source_url="https://example.test/a",
            guideline_year=2026,
            section="General",
            chunk_text="A1C and many other topics mention diagnosis separately.",
            score=0.1,
        ),
        GuidelineChunk(
            chunk_id="b",
            source_name="B",
            source_url="https://example.test/b",
            guideline_year=2026,
            section="Specific",
            chunk_text="A1C diagnosis criteria are listed here.",
            score=0.1,
        ),
    ]

    reranked = rerank_guideline_chunks(query="A1C diagnosis criteria", chunks=chunks, limit=2)

    assert reranked[0].chunk_id == "b"
