"""Unit tests for the cross-encoder reranker.

Mocks the model. Real-model loading + scoring is exercised by the
opt-in smoke test at the bottom of the file (skipped by default since
loading BAAI/bge-reranker-base downloads ~280MB).
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import pytest

from app.rag.reranker import DEFAULT_RERANKER_MODEL, Reranker
from app.rag.retriever import RetrievedChunk


def _chunk(chunk_id: str, text: str = "body") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        source="ada",
        source_version="2025",
        section="S",
        text=text,
        rrf_score=0.5,
    )


def _fake_model(scores: list[float]) -> MagicMock:
    """Mock model whose .predict(pairs) returns the given scores in order."""
    model = MagicMock()
    model.predict = MagicMock(return_value=scores)
    return model


# -- Initialization ----------------------------------------------------------


def test_default_model_id() -> None:
    r = Reranker()
    assert r.model_id == DEFAULT_RERANKER_MODEL
    assert not r.degraded


def test_env_var_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_RERANKER_MODEL", "ms-marco-MiniLM-L-12-v2")
    r = Reranker()
    assert r.model_id == "ms-marco-MiniLM-L-12-v2"


def test_explicit_model_id_wins_over_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_RERANKER_MODEL", "from-env")
    r = Reranker(model_id="explicit-model")
    assert r.model_id == "explicit-model"


# -- rerank: scoring + ordering ----------------------------------------------


def test_rerank_orders_by_score_desc() -> None:
    candidates = [_chunk("a", "text-a"), _chunk("b", "text-b"), _chunk("c", "text-c")]
    # Scores out-of-order: c highest, then a, then b
    model = _fake_model([0.5, 0.1, 0.9])
    r = Reranker(model=model)
    result = r.rerank("query", candidates, top_k=3)
    assert [c.chunk_id for c in result] == ["c", "a", "b"]
    assert [c.rerank_score for c in result] == [0.9, 0.5, 0.1]


def test_rerank_calls_model_with_query_text_pairs() -> None:
    candidates = [_chunk("a", "alpha"), _chunk("b", "beta")]
    model = _fake_model([0.7, 0.3])
    r = Reranker(model=model)
    r.rerank("my query", candidates)
    pairs_arg = model.predict.call_args[0][0]
    assert pairs_arg == [("my query", "alpha"), ("my query", "beta")]


def test_rerank_truncates_to_top_k() -> None:
    candidates = [_chunk(f"c{i}", f"text-{i}") for i in range(10)]
    scores = [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.0]
    model = _fake_model(scores)
    r = Reranker(model=model)
    result = r.rerank("q", candidates, top_k=3)
    assert len(result) == 3
    assert [c.chunk_id for c in result] == ["c0", "c1", "c2"]


def test_rerank_preserves_diagnostic_fields() -> None:
    candidates = [
        RetrievedChunk(
            chunk_id="x", source="ada", source_version="2025", section="S",
            text="body", bm25_rank=3, bm25_score=0.4,
            vector_rank=1, vector_distance=0.05, rrf_score=0.7,
        ),
    ]
    model = _fake_model([0.95])
    r = Reranker(model=model)
    [result] = r.rerank("q", candidates)
    # rerank_score is set
    assert result.rerank_score == 0.95
    # Earlier diagnostics are preserved.
    assert result.bm25_rank == 3
    assert result.vector_rank == 1
    assert result.rrf_score == 0.7


def test_rerank_empty_candidates_returns_empty() -> None:
    r = Reranker(model=_fake_model([]))
    assert r.rerank("q", []) == []


def test_rerank_top_k_zero_returns_empty() -> None:
    r = Reranker(model=_fake_model([0.5]))
    assert r.rerank("q", [_chunk("a")], top_k=0) == []


def test_rerank_handles_more_candidates_than_top_k() -> None:
    """Sanity: scoring N candidates and returning top-K << N must work."""
    candidates = [_chunk(f"c{i}") for i in range(30)]
    scores = list(reversed([float(i) for i in range(30)]))  # c0=29, c29=0
    model = _fake_model(scores)
    r = Reranker(model=model)
    result = r.rerank("q", candidates, top_k=5)
    assert len(result) == 5
    assert [c.chunk_id for c in result] == ["c0", "c1", "c2", "c3", "c4"]


# -- Fallback path -----------------------------------------------------------


def test_rerank_falls_back_to_rrf_order_when_model_load_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = Reranker(model_id="this-model-does-not-exist")
    # Patch _ensure_model to simulate a load failure (rather than actually
    # trying to download a fake model name).
    monkeypatch.setattr(r, "_ensure_model", lambda: None)
    r._load_failed = True
    candidates = [_chunk("a"), _chunk("b"), _chunk("c")]
    result = r.rerank("q", candidates, top_k=2)
    # Fallback returns candidates[:top_k] (RRF order, no rerank_score)
    assert [c.chunk_id for c in result] == ["a", "b"]
    assert all(c.rerank_score is None for c in result)
    assert r.degraded


def test_rerank_marks_degraded_on_real_load_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inject a model_id that triggers a real load failure (no mock).

    Uses an obviously-invalid model id; sentence_transformers raises;
    the reranker catches and sets degraded=True.
    """

    def fake_load(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("simulated load failure")

    # Patch CrossEncoder so the real lazy import path is exercised.
    import sentence_transformers

    monkeypatch.setattr(sentence_transformers, "CrossEncoder", fake_load)
    r = Reranker(model_id="dummy-model")
    candidates = [_chunk("a"), _chunk("b")]
    result = r.rerank("q", candidates, top_k=1)
    assert r.degraded
    assert [c.chunk_id for c in result] == ["a"]
    assert result[0].rerank_score is None


# -- Real-model smoke test (skipped by default) ------------------------------


@pytest.mark.skipif(
    os.environ.get("COPILOT_TEST_LIVE_RERANKER") != "1",
    reason="Loads BAAI/bge-reranker-base (~280MB). Set COPILOT_TEST_LIVE_RERANKER=1 to run.",
)
def test_real_reranker_orders_obviously_relevant_above_irrelevant() -> None:
    """Smoke test: real cross-encoder must rank the on-topic chunk above
    off-topic chunks. Tiny inputs so it's still fast (<2s after load)."""
    r = Reranker()
    query = "What is the A1C diagnostic threshold for type 2 diabetes?"
    candidates = [
        _chunk(
            "off-topic-1",
            "The capital of France is Paris. The Eiffel Tower is a popular attraction.",
        ),
        _chunk(
            "on-topic",
            "An A1C value of 6.5% or higher confirms the diagnosis of diabetes mellitus.",
        ),
        _chunk(
            "off-topic-2",
            "The Apollo 11 mission landed on the Moon in July 1969.",
        ),
    ]
    result = r.rerank(query, candidates, top_k=3)
    assert result[0].chunk_id == "on-topic"
    assert result[0].rerank_score is not None
    assert result[0].rerank_score > result[-1].rerank_score
