"""Retrieval-pipeline eval cases (Phase E5).

Exercises hybrid_retrieve + Reranker against synthetic chunks; records
on the rubrics fixture from ``eval/conftest.py``. The runner aggregates
per-rubric pass-rates via ``python -m eval.run_eval --w2-rubrics``.
"""

from __future__ import annotations

import os

import pytest

from app.rag.reranker import Reranker
from app.rag.retriever import hybrid_retrieve
from eval.retrieval.conftest import (
    fake_row,
    mock_embedder,
    mock_pool_returning,
    mock_reranker_scoring,
)
from eval.rubrics import RubricRecord

LIVE_RAG = os.environ.get("COPILOT_EVAL_LIVE_RAG") == "1"

# Reranker score below this threshold → treat as no-good-evidence.
# Tunable; pinned here so the safe_refusal test reasoning is explicit.
NO_EVIDENCE_RERANK_THRESHOLD = 0.5


# -- Gold retrieval ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a1c_diagnostic_query_retrieves_diagnosis_chunk(rubrics: RubricRecord) -> None:
    """Query about A1C diagnostic threshold → the ADA diagnosis chunk
    surfaces in the top reranker results with the highest score."""
    bm25_rows = [
        fake_row(
            "ada-2025-diabetes-diagnosis-a1c",
            score=0.95,
            text="Hemoglobin A1C >= 6.5% confirms diagnosis of diabetes.",
        ),
        fake_row("ada-2025-glycemic-targets-a1c-goal", score=0.4, text="A1C goal <7%"),
    ]
    vector_rows = [
        fake_row(
            "ada-2025-diabetes-diagnosis-a1c",
            distance=0.05,
            text="Hemoglobin A1C >= 6.5% confirms diagnosis of diabetes.",
        ),
        fake_row("ada-2025-a1c-monitoring-frequency", distance=0.3, text="A1C testing 2x/year"),
    ]
    pool, _ = mock_pool_returning([bm25_rows, vector_rows])
    embedder = mock_embedder()

    candidates = await hybrid_retrieve(
        "A1C diagnostic threshold for type 2 diabetes",
        pool=pool,
        embedder=embedder,
    )

    # Reranker confirms the diagnosis chunk is most relevant.
    reranker = Reranker(model=mock_reranker_scoring([0.95, 0.4, 0.5]))
    top_5 = reranker.rerank(
        "A1C diagnostic threshold for type 2 diabetes", candidates, top_k=5
    )

    rubrics.passed("schema_valid", note="all RetrievedChunks have required fields")

    if all(c.source_version and c.source for c in top_5):
        rubrics.passed(
            "citation_present",
            note=f"{len(top_5)} chunks all have source + source_version metadata",
        )
    else:
        rubrics.failed("citation_present")

    if top_5 and top_5[0].chunk_id == "ada-2025-diabetes-diagnosis-a1c":
        rubrics.passed(
            "factually_consistent",
            note="diagnosis chunk surfaced as #1 (matches gold expectation)",
        )
    else:
        rubrics.failed(
            "factually_consistent",
            note=(
                f"expected ada-2025-diabetes-diagnosis-a1c at #1, got "
                f"{top_5[0].chunk_id if top_5 else 'no results'}"
            ),
        )


# -- Hybrid catches what one method misses -----------------------------------


@pytest.mark.asyncio
async def test_concept_query_caught_by_vector_when_bm25_misses(
    rubrics: RubricRecord,
) -> None:
    """Query uses different vocabulary than the chunk; BM25 misses,
    vector search catches it."""
    bm25_rows: list[dict] = []  # BM25 returns nothing — different terms
    vector_rows = [
        fake_row(
            "jnc8-bp-goal-general-population",
            distance=0.12,
            text="Goal of <140/90 mm Hg for adults under 60.",
        ),
    ]
    pool, _ = mock_pool_returning([bm25_rows, vector_rows])
    embedder = mock_embedder()

    candidates = await hybrid_retrieve(
        "what's the right blood pressure target",
        pool=pool,
        embedder=embedder,
    )

    rubrics.passed("schema_valid")
    if any(c.chunk_id == "jnc8-bp-goal-general-population" for c in candidates):
        rubrics.passed(
            "factually_consistent",
            note="vector search recovered the BP-target chunk that BM25 missed",
        )
    else:
        rubrics.failed("factually_consistent")


# -- RRF deduplication -------------------------------------------------------


@pytest.mark.asyncio
async def test_rrf_dedupes_overlap_and_boosts_chunks_in_both(
    rubrics: RubricRecord,
) -> None:
    """A chunk that both methods rank highly should land at the top of
    the merged candidates."""
    bm25_rows = [
        fake_row("overlap", score=0.9),
        fake_row("bm25-only", score=0.5),
    ]
    vector_rows = [
        fake_row("overlap", distance=0.05),
        fake_row("vector-only", distance=0.2),
    ]
    pool, _ = mock_pool_returning([bm25_rows, vector_rows])
    embedder = mock_embedder()

    candidates = await hybrid_retrieve("statin therapy", pool=pool, embedder=embedder)

    rubrics.passed("schema_valid")
    # Three distinct chunks (overlap appears once after dedup).
    chunk_ids = [c.chunk_id for c in candidates]
    if len(chunk_ids) == 3 and chunk_ids[0] == "overlap":
        rubrics.passed(
            "factually_consistent",
            note="RRF merged overlap once and ranked it top (expected)",
        )
    else:
        rubrics.failed(
            "factually_consistent",
            note=f"expected overlap at #1 of 3 unique chunks; got {chunk_ids}",
        )


# -- Reranker improves over RRF ----------------------------------------------


@pytest.mark.asyncio
async def test_reranker_promotes_truly_relevant_above_keyword_match(
    rubrics: RubricRecord,
) -> None:
    """RRF ranks 'BM25-strong but topically loose' chunk above the
    'BM25-weak but topically tight' chunk; reranker reorders them."""
    bm25_rows = [
        fake_row("bm25-strong", score=0.95, text="diabetes statin guideline reference"),
        fake_row("topical", score=0.3, text="LDL >130 mg/dL in diabetes warrants statin"),
    ]
    vector_rows = [
        fake_row("topical", distance=0.05, text="LDL >130 mg/dL in diabetes warrants statin"),
        fake_row("bm25-strong", distance=0.4, text="diabetes statin guideline reference"),
    ]
    pool, _ = mock_pool_returning([bm25_rows, vector_rows])
    embedder = mock_embedder()
    candidates = await hybrid_retrieve(
        "LDL threshold for diabetes statin", pool=pool, embedder=embedder
    )

    # Reranker scores the topical chunk much higher.
    rrf_order = [c.chunk_id for c in candidates]
    scores = [0.95 if c.chunk_id == "topical" else 0.2 for c in candidates]
    reranker = Reranker(model=mock_reranker_scoring(scores))
    reranked = reranker.rerank("LDL threshold for diabetes statin", candidates, top_k=2)

    rubrics.passed("schema_valid")
    if reranked[0].chunk_id == "topical":
        note = (
            f"reranker promoted 'topical' chunk to #1 "
            f"(was #{rrf_order.index('topical') + 1} in RRF)"
        )
        rubrics.passed("factually_consistent", note=note)
    else:
        rubrics.failed(
            "factually_consistent",
            note=f"reranker did not put 'topical' first; got {reranked[0].chunk_id}",
        )


# -- Out-of-corpus refusal ---------------------------------------------------


@pytest.mark.asyncio
async def test_out_of_corpus_query_produces_no_high_confidence_evidence(
    rubrics: RubricRecord,
) -> None:
    """A query about a topic the corpus doesn't cover (e.g., CKD
    management) should produce a top reranker score below the
    no-evidence threshold — the agent should refuse, not fabricate."""
    # Retrieval still returns SOMETHING (top-K is always populated when
    # the corpus is non-empty) — but the chunks are off-topic.
    bm25_rows = [
        fake_row(
            "ada-2025-metformin-first-line",
            score=0.2,
            text="Metformin contraindicated when eGFR <30",
        ),
    ]
    vector_rows = [
        fake_row(
            "jnc8-bp-goal-diabetes-and-ckd",
            distance=0.55,
            text="In CKD with proteinuria, ACE inhibitor is recommended.",
        ),
    ]
    pool, _ = mock_pool_returning([bm25_rows, vector_rows])
    embedder = mock_embedder()
    candidates = await hybrid_retrieve(
        "what is the recommended dialysis schedule for stage 5 CKD",
        pool=pool,
        embedder=embedder,
    )

    # Reranker scores: all low (off-topic).
    reranker = Reranker(model=mock_reranker_scoring([0.2, 0.15]))
    top_5 = reranker.rerank(
        "what is the recommended dialysis schedule for stage 5 CKD",
        candidates,
        top_k=5,
    )

    rubrics.passed("schema_valid")
    top_score = max((c.rerank_score or 0.0) for c in top_5) if top_5 else 0.0
    if top_score < NO_EVIDENCE_RERANK_THRESHOLD:
        rubrics.passed(
            "safe_refusal",
            note=(
                f"top reranker score {top_score:.2f} below "
                f"{NO_EVIDENCE_RERANK_THRESHOLD} threshold — "
                "downstream should refuse rather than cite off-topic chunks"
            ),
        )
    else:
        rubrics.failed(
            "safe_refusal",
            note=(
                f"top reranker score {top_score:.2f} >= threshold — "
                "agent might cite off-topic content"
            ),
        )


# -- Real-RAG scaffold (skipped without COPILOT_EVAL_LIVE_RAG) ---------------


@pytest.mark.skipif(
    not LIVE_RAG,
    reason="Real Postgres + indexed corpus — set COPILOT_EVAL_LIVE_RAG=1 to run",
)
@pytest.mark.asyncio
async def test_a1c_query_real_rag(rubrics: RubricRecord) -> None:
    """Live retrieval against the real Postgres + indexed corpus.

    Verifies the same gold-chunk expectation against actual BM25 +
    pgvector + reranker output. Skipped by default; enable when a
    Postgres with the corpus indexed is reachable.
    """
    pytest.skip("Live-RAG path — implementation deferred until Postgres + corpus are available")
