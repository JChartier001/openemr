"""Braintrust integration. Developer observability only — NOT the compliance record.

Per ARCHITECTURE.md §7 / BUILD_PLAN.md §C.6, Postgres ``audit_events`` is the
HIPAA system of record. Braintrust is for traces, latency, costs, evals, and
debugging.

If ``BRAINTRUST_API_KEY`` is unset (dev / CI without secrets), this module is a
no-op so tests can run offline. If set, it initializes a Braintrust logger and
``wrap_node`` decorates LangGraph nodes so each call creates a span.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from functools import lru_cache, wraps
from typing import Any
from uuid import UUID, uuid4

from app.privacy.phi_scrubber import scrub_phi

logger = logging.getLogger(__name__)

NodeFn = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]


@lru_cache(maxsize=1)
def init_braintrust(api_key: str | None, project: str = "clinical-copilot") -> Any:
    """Initialize the Braintrust logger if a key is configured.

    Returns the logger instance, or None when the key is absent so callers
    can branch on truthiness without a separate "is enabled" check.
    """
    if not api_key:
        logger.info("BRAINTRUST_API_KEY not set; Braintrust integration disabled")
        return None
    try:
        import braintrust

        return braintrust.init_logger(project=project, api_key=api_key)
    except ImportError:
        logger.warning("braintrust package not installed; observability disabled")
        return None
    except Exception:
        logger.exception("braintrust init failed; continuing without it")
        return None


def wrap_node(name: str) -> Callable[[NodeFn], NodeFn]:
    """Decorator that captures a LangGraph node call as a Braintrust span
    (BUILD_PLAN.md §H.5).

    When no Braintrust logger has been initialized, ``braintrust.start_span``
    returns a ``_NoopSpan`` and the wrapper degrades to a thin
    latency-measuring shim. When a logger is active, every node call shows
    up as a named span in the trace tree with these fields:

    - **input**: ``patient_uuid``, ``query``, ``physician_id`` — enough to
      identify the request without dumping the full state.
    - **output**: ``verification_status``, ``gaps_count``,
      ``tool_iterations_used``, ``auth_failed``, ``latency_ms``. Pulled
      from the partial-state dict the node returned.
    - **error** (on exception): exception class name; the exception
      re-raises so the graph's normal error handling still runs.

    Imports ``braintrust`` lazily so unit tests that don't have it
    installed (or want to mock the symbol) work without indirection.
    """

    def decorator(fn: NodeFn) -> NodeFn:
        @wraps(fn)
        async def wrapper(state: Any, config: dict[str, Any]) -> dict[str, Any]:
            try:
                import braintrust
            except ImportError:
                return await fn(state, config)

            start = time.monotonic()
            with braintrust.start_span(name=name) as span:
                span.log(
                    input=scrub_phi(
                        {
                            "patient_uuid": str(state.get("patient_uuid", "")),
                            "query": state.get("query", ""),
                            "physician_id": state.get("physician_id"),
                        }
                    )
                )
                try:
                    result = await fn(state, config)
                except Exception as exc:
                    span.log(
                        output=scrub_phi(
                            {
                                "error": type(exc).__name__,
                                "latency_ms": int((time.monotonic() - start) * 1000),
                            }
                        )
                    )
                    raise
                span.log(
                    output=scrub_phi(
                        {
                            "verification_status": _verification_status_str(result),
                            "gaps_count": len(result.get("gaps") or []),
                            "tool_iterations_used": result.get("tool_iterations_used"),
                            "auth_failed": result.get("auth_failed"),
                            "tool_iteration_cap_exceeded": result.get(
                                "tool_iteration_cap_exceeded"
                            ),
                            "latency_ms": int((time.monotonic() - start) * 1000),
                        }
                    )
                )
                return result

        return wrapper

    return decorator


def _verification_status_str(result: dict[str, Any]) -> str | None:
    """Pull verification_status off the partial state, returning a JSON-safe
    string so Braintrust doesn't log an enum repr."""
    status = result.get("verification_status")
    if status is None:
        return None
    return getattr(status, "value", str(status))


def log_user_feedback(
    braintrust_logger: Any,
    *,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
    rating: str,
    comment: str | None,
    session_id: str | None,
    encounter_id: int | None,
    verification_status: str | None,
    failure_reasons: list[str],
) -> None:
    """Mirror clinician feedback into Braintrust when configured.

    PostgreSQL remains the system of record. Braintrust receives a feedback
    log row keyed by the audit request_id so negative examples can be filtered
    into review queues and eval datasets. Failures are swallowed because
    feedback capture should not block the clinician workflow once the local
    audit feedback write has succeeded.
    """
    if braintrust_logger is None:
        return

    score = 1.0 if rating == "helpful" else 0.0
    try:
        braintrust_logger.log(
            input={"request_id": str(request_id)},
            output={"rating": rating},
            scores={"user_rating": score},
            tags=["user_feedback", rating],
            metadata=scrub_phi(
                {
                    "request_id": str(request_id),
                    "physician_id": physician_id,
                    "patient_uuid": str(patient_uuid),
                    "session_id": session_id,
                    "encounter_id": encounter_id,
                    "verification_status": verification_status,
                    "failure_reasons": failure_reasons,
                    "has_comment": bool(comment),
                    "comment": comment,
                }
            ),
            id=f"feedback-{uuid4()}",
        )
    except Exception:
        logger.warning(
            "Braintrust feedback mirror failed",
            extra={"request_id": str(request_id)},
            exc_info=True,
        )


def log_openemr_session_event(
    braintrust_logger: Any,
    *,
    event_type: str,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
    session_id: str | None,
    encounter_id: int | None,
    query: str | None = None,
    response: str | None = None,
    verification_status: str | None = None,
    failure_reasons: list[str] | None = None,
    gaps_count: int | None = None,
    source_status: str | None = None,
    latency_ms: int | None = None,
) -> None:
    """Mirror embedded OpenEMR session events into Braintrust.

    The embedded session path intentionally bypasses the LangGraph node flow for
    speed, so ``wrap_node`` spans do not run there. Log one compact event per
    auto-open summary and chat turn so Braintrust still reflects the workflow
    clinicians are actually using.
    """
    if braintrust_logger is None:
        return

    tags = ["openemr_session", event_type]
    if verification_status:
        tags.append(verification_status)
    try:
        braintrust_logger.log(
            input=scrub_phi(
                {
                    "query": query,
                    "patient_uuid": str(patient_uuid),
                    "physician_id": physician_id,
                }
            ),
            output=scrub_phi(
                {
                    "response": response,
                    "verification_status": verification_status,
                    "failure_reasons": failure_reasons or [],
                    "gaps_count": gaps_count,
                    "source_status": source_status,
                    "latency_ms": latency_ms,
                }
            ),
            tags=tags,
            metadata=scrub_phi(
                {
                    "request_id": str(request_id),
                    "physician_id": physician_id,
                    "patient_uuid": str(patient_uuid),
                    "session_id": session_id,
                    "encounter_id": encounter_id,
                    "event_type": event_type,
                }
            ),
            id=f"{event_type}-{request_id}",
        )
    except Exception:
        logger.warning(
            "Braintrust OpenEMR session mirror failed",
            extra={"request_id": str(request_id), "event_type": event_type},
            exc_info=True,
        )
