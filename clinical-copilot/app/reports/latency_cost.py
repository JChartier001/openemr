"""Latency and recorded-cost report for the Clinical Co-Pilot MVP."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import asyncpg

DEFAULT_DSN = "postgres://copilot:copilot_dev_password@postgres:5432/copilot_audit"

_OVERALL_SQL = """
SELECT
    COUNT(*)::int AS audit_events,
    COUNT(DISTINCT request_id)::int AS requests,
    COUNT(*) FILTER (WHERE event_type = 'request_completed')::int AS completed_requests,
    COUNT(*) FILTER (WHERE event_type = 'request_failed')::int AS failed_requests,
    COUNT(latency_ms)::int AS latency_rows,
    ROUND(AVG(latency_ms))::int AS avg_latency_ms,
    ROUND(percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms))::int AS p50_latency_ms,
    ROUND(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms))::int AS p95_latency_ms,
    MAX(latency_ms)::int AS max_latency_ms,
    COALESCE(SUM(token_input), 0)::bigint AS token_input,
    COALESCE(SUM(token_output), 0)::bigint AS token_output,
    COALESCE(SUM(cost_usd), 0)::text AS cost_usd,
    COUNT(cost_usd)::int AS cost_rows,
    COUNT(*) FILTER (WHERE cost_usd IS NULL)::int AS cost_missing_rows
FROM audit_events
WHERE created_at >= $1
"""

_REQUEST_COMPLETED_SQL = """
SELECT
    COUNT(*)::int AS count,
    ROUND(AVG(latency_ms))::int AS avg_latency_ms,
    ROUND(percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms))::int AS p50_latency_ms,
    ROUND(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms))::int AS p95_latency_ms,
    MAX(latency_ms)::int AS max_latency_ms
FROM audit_events
WHERE created_at >= $1
  AND event_type = 'request_completed'
"""

_BY_EVENT_SQL = """
SELECT
    event_type,
    COUNT(*)::int AS count,
    COUNT(latency_ms)::int AS latency_rows,
    ROUND(AVG(latency_ms))::int AS avg_latency_ms,
    ROUND(percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms))::int AS p50_latency_ms,
    ROUND(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms))::int AS p95_latency_ms,
    MAX(latency_ms)::int AS max_latency_ms,
    COALESCE(SUM(cost_usd), 0)::text AS cost_usd
FROM audit_events
WHERE created_at >= $1
GROUP BY event_type
ORDER BY count DESC, event_type
"""

_BY_TOOL_SQL = """
SELECT
    tool_name,
    COUNT(*)::int AS count,
    COUNT(latency_ms)::int AS latency_rows,
    ROUND(AVG(latency_ms))::int AS avg_latency_ms,
    ROUND(percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms))::int AS p50_latency_ms,
    ROUND(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms))::int AS p95_latency_ms,
    MAX(latency_ms)::int AS max_latency_ms,
    COALESCE(SUM(cost_usd), 0)::text AS cost_usd
FROM audit_events
WHERE created_at >= $1
  AND tool_name IS NOT NULL
GROUP BY tool_name
ORDER BY count DESC, tool_name
"""

_EXTRACTIONS_SQL = """
SELECT
    COUNT(*)::int AS extraction_rows,
    COUNT(*) FILTER (WHERE is_current)::int AS current_extractions,
    COALESCE(SUM(field_count), 0)::bigint AS extracted_fields,
    COUNT(vlm_tokens_in)::int AS token_rows,
    COALESCE(SUM(vlm_tokens_in), 0)::bigint AS vlm_tokens_in,
    COALESCE(SUM(vlm_tokens_out), 0)::bigint AS vlm_tokens_out,
    COALESCE(SUM(cost_usd), 0)::text AS cost_usd,
    COUNT(cost_usd)::int AS cost_rows,
    COUNT(*) FILTER (WHERE cost_usd IS NULL)::int AS cost_missing_rows
FROM extractions
WHERE created_at >= $1
"""

_EXTRACTIONS_BY_DOC_TYPE_SQL = """
SELECT
    doc_type,
    COUNT(*)::int AS count,
    COUNT(*) FILTER (WHERE is_current)::int AS current_count,
    COALESCE(SUM(field_count), 0)::bigint AS extracted_fields,
    COALESCE(SUM(cost_usd), 0)::text AS cost_usd
FROM extractions
WHERE created_at >= $1
GROUP BY doc_type
ORDER BY count DESC, doc_type
"""


async def fetch_report_data(*, dsn: str, since: datetime) -> dict[str, Any]:
    conn = await asyncpg.connect(dsn)
    try:
        overall = _row(await conn.fetchrow(_OVERALL_SQL, since))
        completed = _row(await conn.fetchrow(_REQUEST_COMPLETED_SQL, since))
        by_event = [_row(row) for row in await conn.fetch(_BY_EVENT_SQL, since)]
        by_tool = [_row(row) for row in await conn.fetch(_BY_TOOL_SQL, since)]
        try:
            extractions = _row(await conn.fetchrow(_EXTRACTIONS_SQL, since))
            extractions_by_doc_type = [
                _row(row) for row in await conn.fetch(_EXTRACTIONS_BY_DOC_TYPE_SQL, since)
            ]
        except asyncpg.UndefinedTableError:
            extractions = _empty_extractions()
            extractions_by_doc_type = []
    finally:
        await conn.close()
    return {
        "overall": overall,
        "request_completed": completed,
        "by_event": by_event,
        "by_tool": by_tool,
        "extractions": extractions,
        "extractions_by_doc_type": extractions_by_doc_type,
    }


def render_markdown(
    data: dict[str, Any],
    *,
    generated_at: datetime,
    since: datetime,
) -> str:
    overall = data["overall"]
    completed = data["request_completed"]
    extractions = data["extractions"]
    total_cost = _decimal(overall["cost_usd"]) + _decimal(extractions["cost_usd"])
    lines = [
        "# Clinical Co-Pilot Latency and Cost Report",
        "",
        f"- Generated: {generated_at.isoformat()}",
        f"- Window start: {since.isoformat()}",
        f"- Window length: {_duration_label(generated_at - since)}",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Audit events | {_int(overall['audit_events'])} |",
        f"| Unique requests | {_int(overall['requests'])} |",
        f"| Completed requests | {_int(overall['completed_requests'])} |",
        f"| Failed requests | {_int(overall['failed_requests'])} |",
        f"| Completed request p50 latency | {_ms(completed['p50_latency_ms'])} |",
        f"| Completed request p95 latency | {_ms(completed['p95_latency_ms'])} |",
        f"| Completed request max latency | {_ms(completed['max_latency_ms'])} |",
        f"| Tool/extraction fields returned | {_int(extractions['extracted_fields'])} |",
        f"| Audit token input | {_int(overall['token_input'])} |",
        f"| Audit token output | {_int(overall['token_output'])} |",
        f"| Extraction VLM token input | {_int(extractions['vlm_tokens_in'])} |",
        f"| Extraction VLM token output | {_int(extractions['vlm_tokens_out'])} |",
        f"| Recorded audit cost | {_money(overall['cost_usd'])} |",
        f"| Recorded extraction cost | {_money(extractions['cost_usd'])} |",
        f"| Total recorded cost | {_money(total_cost)} |",
        "",
        "## Event Latency",
        "",
        _latency_table(data["by_event"], label_key="event_type"),
        "",
        "## Tool Latency",
        "",
        _latency_table(data["by_tool"], label_key="tool_name"),
        "",
        "## Document Extraction Cost",
        "",
        _extraction_table(data["extractions_by_doc_type"]),
        "",
        "## Cost Coverage",
        "",
        "| Source | Rows with cost | Rows missing cost |",
        "|---|---:|---:|",
        f"| audit_events | {_int(overall['cost_rows'])} | {_int(overall['cost_missing_rows'])} |",
        (
            f"| extractions | {_int(extractions['cost_rows'])} | "
            f"{_int(extractions['cost_missing_rows'])} |"
        ),
        "",
        (
            "Cost fields report recorded provider/model costs only. Infrastructure costs "
            "are outside this Postgres report. If rows are missing cost, the request was "
            "timed but provider token/cost usage was not captured for that path."
        ),
        "",
    ]
    return "\n".join(lines)


def render_json(
    data: dict[str, Any],
    *,
    generated_at: datetime,
    since: datetime,
) -> str:
    payload = {
        "generated_at": generated_at.isoformat(),
        "since": since.isoformat(),
        **_jsonable(data),
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def _latency_table(rows: Sequence[dict[str, Any]], *, label_key: str) -> str:
    if not rows:
        return "_No rows in this window._"
    lines = [
        "| Name | Count | Latency rows | Avg | P50 | P95 | Max | Recorded cost |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    str(row[label_key]),
                    str(_int(row["count"])),
                    str(_int(row["latency_rows"])),
                    _ms(row["avg_latency_ms"]),
                    _ms(row["p50_latency_ms"]),
                    _ms(row["p95_latency_ms"]),
                    _ms(row["max_latency_ms"]),
                    _money(row["cost_usd"]),
                ]
            )
            + " |"
        )
    return "\n".join(lines)


def _extraction_table(rows: Sequence[dict[str, Any]]) -> str:
    if not rows:
        return "_No extraction rows in this window._"
    lines = [
        "| Doc type | Rows | Current | Fields | Recorded cost |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    str(row["doc_type"]),
                    str(_int(row["count"])),
                    str(_int(row["current_count"])),
                    str(_int(row["extracted_fields"])),
                    _money(row["cost_usd"]),
                ]
            )
            + " |"
        )
    return "\n".join(lines)


def _row(row: asyncpg.Record | None) -> dict[str, Any]:
    return dict(row) if row is not None else {}


def _empty_extractions() -> dict[str, Any]:
    return {
        "extraction_rows": 0,
        "current_extractions": 0,
        "extracted_fields": 0,
        "token_rows": 0,
        "vlm_tokens_in": 0,
        "vlm_tokens_out": 0,
        "cost_usd": "0",
        "cost_rows": 0,
        "cost_missing_rows": 0,
    }


def _duration_label(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    hours, remainder = divmod(seconds, 3600)
    minutes, _seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _ms(value: object) -> str:
    if value is None:
        return "-"
    return f"{_int(value)} ms"


def _money(value: object) -> str:
    return "$" + format(_decimal(value), ".6f")


def _decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None:
        return Decimal("0")
    return Decimal(str(value))


def _int(value: object) -> int:
    if value is None:
        return 0
    return int(value)


def _jsonable(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn",
        default=os.environ.get("COPILOT_POSTGRES_DSN", DEFAULT_DSN),
        help="Postgres DSN; defaults to COPILOT_POSTGRES_DSN.",
    )
    parser.add_argument(
        "--since-hours",
        type=float,
        default=24.0,
        help="Report window in hours ending now. Default: 24.",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format. Default: markdown.",
    )
    return parser.parse_args()


async def _amain() -> int:
    args = _parse_args()
    generated_at = datetime.now(UTC)
    since = generated_at - timedelta(hours=args.since_hours)
    data = await fetch_report_data(dsn=args.dsn, since=since)
    if args.format == "json":
        print(render_json(data, generated_at=generated_at, since=since))
    else:
        print(render_markdown(data, generated_at=generated_at, since=since))
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_amain()))


if __name__ == "__main__":
    main()
