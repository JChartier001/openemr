"""Braintrust integration. Developer observability only — NOT the compliance record.

Per ARCHITECTURE.md §7 / BUILD_PLAN.md §C.6, Postgres ``audit_events`` is the
HIPAA system of record. Braintrust is for traces, latency, costs, evals, and
debugging.

If ``BRAINTRUST_API_KEY`` is unset (dev / CI without secrets), this module is a
no-op so tests can run offline. If set, it initializes a Braintrust logger that
the agent can wrap LangGraph nodes in.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)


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
