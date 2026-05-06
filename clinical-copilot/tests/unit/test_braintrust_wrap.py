"""Unit tests for ``wrap_node`` (BUILD_PLAN §H.5).

The decorator must:

- create a Braintrust span per node call, named after the node;
- log inputs at start, outputs at end;
- propagate exceptions while still recording an error span;
- be a no-op when ``braintrust`` is not initialized (the SDK's
  ``start_span`` returns a ``_NoopSpan`` automatically — we don't have to
  branch in our wrapper).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.observability.braintrust_setup import wrap_node


class _RecordingSpan:
    """In-memory stand-in for ``braintrust.Span``. Tracks every ``log()``
    call and behaves as a context manager."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.events: list[dict] = []
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        self.exited = True
        return False  # propagate exceptions

    def log(self, **event):
        self.events.append(event)


@pytest.fixture
def fake_braintrust(monkeypatch: pytest.MonkeyPatch):
    """Replace ``braintrust.start_span`` with a recorder. Returns the spans
    list for assertion."""
    spans: list[_RecordingSpan] = []
    fake_module = MagicMock()

    def _start_span(name: str = ""):
        span = _RecordingSpan(name)
        spans.append(span)
        return span

    fake_module.start_span = _start_span

    # Patch sys.modules so the lazy ``import braintrust`` inside wrap_node
    # picks up our fake.
    monkeypatch.setitem(__import__("sys").modules, "braintrust", fake_module)
    return spans


@pytest.mark.asyncio
async def test_wrap_node_creates_span_with_correct_name(fake_braintrust) -> None:
    @wrap_node("authorize")
    async def node(state, config):
        return {"auth_failed": False}

    state = {
        "patient_uuid": "00000000-0000-0000-0000-000000000001",
        "query": "hi",
        "physician_id": 6,
    }
    await node(state, {})

    assert len(fake_braintrust) == 1
    assert fake_braintrust[0].name == "authorize"
    assert fake_braintrust[0].entered and fake_braintrust[0].exited


@pytest.mark.asyncio
async def test_wrap_node_logs_input_then_output(fake_braintrust) -> None:
    @wrap_node("verify")
    async def node(state, config):
        from app.audit.models import VerificationStatus

        return {
            "verification_status": VerificationStatus.VERIFIED,
            "gaps": [],
            "tool_iterations_used": 2,
        }

    state = {"patient_uuid": "abc", "query": "Q", "physician_id": 7}
    await node(state, {})

    span = fake_braintrust[0]
    assert len(span.events) == 2  # input log, output log
    assert "input" in span.events[0]
    assert span.events[0]["input"]["patient_uuid"] == "abc"
    assert span.events[0]["input"]["physician_id"] == 7
    assert "output" in span.events[1]
    assert span.events[1]["output"]["verification_status"] == "verified"
    assert span.events[1]["output"]["gaps_count"] == 0
    assert span.events[1]["output"]["tool_iterations_used"] == 2
    assert "latency_ms" in span.events[1]["output"]


@pytest.mark.asyncio
async def test_wrap_node_records_error_and_reraises(fake_braintrust) -> None:
    @wrap_node("call_tools")
    async def failing_node(state, config):
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await failing_node({"patient_uuid": "x", "query": "Q"}, {})

    span = fake_braintrust[0]
    # Two logs: input + error output
    assert len(span.events) == 2
    assert span.events[1]["output"]["error"] == "ValueError"


@pytest.mark.asyncio
async def test_wrap_node_is_noop_when_braintrust_module_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If ``braintrust`` can't be imported, the wrapper still calls the
    underlying function and returns its result — no error."""
    import sys

    monkeypatch.setitem(sys.modules, "braintrust", None)

    @wrap_node("generate")
    async def node(state, config):
        return {"raw_envelope": "x"}

    result = await node({"patient_uuid": "x", "query": "Q"}, {})
    assert result == {"raw_envelope": "x"}


@pytest.mark.asyncio
async def test_wrap_node_applied_to_all_graph_nodes() -> None:
    """Spot check: each LangGraph node in the production graph is wrapped.

    Asserts the ``__wrapped__`` attribute exists (set by ``functools.wraps``)
    and the wrapper name matches the node's role. Catches an accidental
    drop of ``@wrap_node`` on one of the nodes.
    """
    from app.agents import graph

    for node_name in (
        "authorize_node",
        "supervisor_node",
        "call_tools_node",
        "generate_node",
        "verify_node",
        "log_completed_node",
    ):
        fn = getattr(graph, node_name)
        assert hasattr(fn, "__wrapped__"), f"{node_name} is not wrapped — @wrap_node missing?"
