"""Latency/cost report rendering tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.reports.latency_cost import render_json, render_markdown


def _data() -> dict[str, object]:
    return {
        "overall": {
            "audit_events": 7,
            "requests": 2,
            "completed_requests": 1,
            "failed_requests": 1,
            "latency_rows": 4,
            "avg_latency_ms": 120,
            "p50_latency_ms": 100,
            "p95_latency_ms": 220,
            "max_latency_ms": 300,
            "token_input": 1000,
            "token_output": 250,
            "cost_usd": "0.012300",
            "cost_rows": 2,
            "cost_missing_rows": 5,
        },
        "request_completed": {
            "count": 1,
            "avg_latency_ms": 180,
            "p50_latency_ms": 180,
            "p95_latency_ms": 180,
            "max_latency_ms": 180,
        },
        "by_event": [
            {
                "event_type": "request_completed",
                "count": 1,
                "latency_rows": 1,
                "avg_latency_ms": 180,
                "p50_latency_ms": 180,
                "p95_latency_ms": 180,
                "max_latency_ms": 180,
                "cost_usd": "0.010000",
            }
        ],
        "by_tool": [
            {
                "tool_name": "attach_and_extract",
                "count": 1,
                "latency_rows": 1,
                "avg_latency_ms": 900,
                "p50_latency_ms": 900,
                "p95_latency_ms": 900,
                "max_latency_ms": 900,
                "cost_usd": "0.002300",
            }
        ],
        "extractions": {
            "extraction_rows": 1,
            "current_extractions": 1,
            "extracted_fields": 5,
            "token_rows": 1,
            "vlm_tokens_in": 500,
            "vlm_tokens_out": 100,
            "cost_usd": "0.004000",
            "cost_rows": 1,
            "cost_missing_rows": 0,
        },
        "extractions_by_doc_type": [
            {
                "doc_type": "lab_pdf",
                "count": 1,
                "current_count": 1,
                "extracted_fields": 5,
                "cost_usd": "0.004000",
            }
        ],
    }


def test_render_markdown_includes_latency_and_cost_sections() -> None:
    generated_at = datetime(2026, 5, 5, 16, 0, tzinfo=UTC)
    since = generated_at - timedelta(hours=24)

    report = render_markdown(_data(), generated_at=generated_at, since=since)

    assert "# Clinical Co-Pilot Latency and Cost Report" in report
    assert "| Completed request p95 latency | 180 ms |" in report
    assert "| Total recorded cost | $0.016300 |" in report
    assert (
        "| attach_and_extract | 1 | 1 | 900 ms | 900 ms | 900 ms | 900 ms | "
        "$0.002300 |"
    ) in report
    assert "| lab_pdf | 1 | 1 | 5 | $0.004000 |" in report


def test_render_json_is_serializable() -> None:
    generated_at = datetime(2026, 5, 5, 16, 0, tzinfo=UTC)
    since = generated_at - timedelta(hours=1)

    report = render_json(_data(), generated_at=generated_at, since=since)

    assert '"generated_at": "2026-05-05T16:00:00+00:00"' in report
    assert '"cost_usd": "0.004000"' in report
