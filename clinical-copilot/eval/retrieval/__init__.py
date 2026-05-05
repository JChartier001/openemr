"""W2 retrieval eval cases (Phase E5).

Each case exercises the BM25 + dense + RRF + rerank pipeline against
synthetic chunks and asserts on the rubrics fixture from
``eval/conftest.py``. Mocked pool / embedder / reranker keep tests
fast and offline; real-DB scaffolds (skip-marked) light up when
``COPILOT_EVAL_LIVE_RAG=1`` is set and a real Postgres + corpus index
exist.
"""
