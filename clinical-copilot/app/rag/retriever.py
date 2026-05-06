"""Small guideline-corpus retriever for the Week 2 MVP."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import asyncpg

from app.audit.logger import AuditLogger
from app.audit.models import AuditEvent, EventType


@dataclass(frozen=True, slots=True)
class GuidelineChunk:
    chunk_id: str
    source_name: str
    source_url: str
    guideline_year: int | None
    section: str
    chunk_text: str
    score: float

    def to_citation(self) -> dict[str, Any]:
        return {
            "source_type": "guideline",
            "source_id": self.chunk_id,
            "page_or_section": self.section,
            "field_or_chunk_id": self.chunk_id,
            "claim": self.section,
            "quote_or_value": self.chunk_text,
            "bbox": None,
        }


def load_corpus(path: str | Path) -> list[dict[str, Any]]:
    corpus_path = Path(path)
    if not corpus_path.is_absolute():
        corpus_path = Path(__file__).resolve().parents[2] / corpus_path
    rows: list[dict[str, Any]] = []
    with corpus_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if stripped:
                rows.append(json.loads(stripped))
    return rows


def retrieve_guideline_chunks(
    *,
    query: str,
    corpus_path: str | Path,
    limit: int = 5,
) -> list[GuidelineChunk]:
    query_terms = _terms(query)
    scored: list[GuidelineChunk] = []
    for row in load_corpus(corpus_path):
        text = f"{row.get('section', '')} {row.get('chunk_text', '')}"
        text_terms = _terms(text)
        overlap = len(query_terms & text_terms)
        if overlap == 0:
            continue
        score = overlap / max(len(query_terms), 1)
        scored.append(
            GuidelineChunk(
                chunk_id=str(row["chunk_id"]),
                source_name=str(row["source_name"]),
                source_url=str(row["source_url"]),
                guideline_year=row.get("guideline_year"),
                section=str(row["section"]),
                chunk_text=str(row["chunk_text"]),
                score=score,
            )
        )
    return rerank_guideline_chunks(query=query, chunks=scored, limit=limit)


def rerank_guideline_chunks(
    *,
    query: str,
    chunks: list[GuidelineChunk],
    limit: int = 5,
) -> list[GuidelineChunk]:
    """Deterministic in-process reranker for the MVP corpus.

    The architecture leaves room for a self-hosted cross-encoder. Until that
    model is baked into the image, this reranker keeps the same local/no-API
    contract and favors exact term and adjacent-term matches over raw FTS rank.
    """
    query_terms = _ordered_terms(query)
    query_bigrams = _bigrams(query_terms)
    reranked: list[GuidelineChunk] = []
    for chunk in chunks:
        text = f"{chunk.section} {chunk.chunk_text}"
        text_terms = _ordered_terms(text)
        term_overlap = len(set(query_terms) & set(text_terms)) / max(len(query_terms), 1)
        bigram_overlap = len(query_bigrams & _bigrams(text_terms)) / max(len(query_bigrams), 1)
        reranked.append(replace(chunk, score=chunk.score + term_overlap + bigram_overlap))
    return sorted(reranked, key=lambda chunk: (-chunk.score, chunk.chunk_id))[:limit]


async def retrieve_guideline_chunks_from_db(
    *,
    conn: asyncpg.Connection,
    query: str,
    limit: int = 5,
) -> list[GuidelineChunk]:
    rows = await conn.fetch(
        """
        WITH search AS (
            SELECT websearch_to_tsquery('english', $1) AS query
        )
        SELECT
            chunk_id,
            source_name,
            source_url,
            guideline_year,
            section,
            chunk_text,
            ts_rank_cd(search_vector, search.query) AS score
        FROM guideline_chunks, search
        WHERE search_vector @@ search.query
        ORDER BY score DESC, chunk_id ASC
        LIMIT $2
        """,
        query,
        limit,
    )
    return [
        GuidelineChunk(
            chunk_id=str(row["chunk_id"]),
            source_name=str(row["source_name"]),
            source_url=str(row["source_url"]),
            guideline_year=row["guideline_year"],
            section=str(row["section"]),
            chunk_text=str(row["chunk_text"]),
            score=float(row["score"]),
        )
        for row in rows
    ]


async def retrieve_guideline_evidence(
    *,
    query: str,
    corpus_path: str | Path,
    conn: asyncpg.Connection | None = None,
    audit_logger: AuditLogger | None = None,
    request_id: Any | None = None,
    physician_id: int | None = None,
    patient_uuid: Any | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    chunks: list[GuidelineChunk] = []
    if conn is not None:
        try:
            chunks = await retrieve_guideline_chunks_from_db(
                conn=conn,
                query=query,
                limit=limit,
            )
        except asyncpg.PostgresError:
            chunks = []
    if not chunks:
        chunks = retrieve_guideline_chunks(query=query, corpus_path=corpus_path, limit=limit)
    else:
        chunks = rerank_guideline_chunks(query=query, chunks=chunks, limit=limit)
    if audit_logger is not None and request_id is not None and physician_id is not None:
        await audit_logger.log(
            AuditEvent(
                request_id=request_id,
                event_type=EventType.RAG_RETRIEVED,
                physician_id=physician_id,
                patient_uuid=patient_uuid,
                query_text=None,
                tool_name="retrieve_guideline_evidence",
                fhir_resource_type="GuidelineChunk",
                fhir_resource_ids=tuple(chunk.chunk_id for chunk in chunks),
                resource_count=len(chunks),
            )
        )
    return [
        {
            "chunk_id": chunk.chunk_id,
            "source_name": chunk.source_name,
            "source_url": chunk.source_url,
            "guideline_year": chunk.guideline_year,
            "section": chunk.section,
            "chunk_text": chunk.chunk_text,
            "score": chunk.score,
            "reranker_used": True,
            "citation": chunk.to_citation(),
        }
        for chunk in chunks
    ]


_TERM_RE = re.compile(r"[a-z0-9]+")
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "for",
        "in",
        "is",
        "of",
        "or",
        "the",
        "to",
        "with",
        "what",
        "should",
        "i",
    }
)


def _terms(text: str) -> set[str]:
    return set(_ordered_terms(text))


def _ordered_terms(text: str) -> tuple[str, ...]:
    return tuple(term for term in _TERM_RE.findall(text.lower()) if term not in _STOP_WORDS)


def _bigrams(terms: tuple[str, ...]) -> set[tuple[str, str]]:
    return set(pairwise(terms))
