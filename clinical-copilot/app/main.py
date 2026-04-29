"""FastAPI entry point for the Clinical Co-Pilot agent."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI

from app.auth.principal import Principal
from app.config import get_settings
from app.db.readonly import create_readonly_pool
from app.guardrails.auth_middleware import get_authenticated_principal


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    app.state.http_client = httpx.AsyncClient(timeout=10.0)
    app.state.mariadb_pool = await create_readonly_pool(settings.mariadb_dsn)
    try:
        yield
    finally:
        app.state.mariadb_pool.close()
        await app.state.mariadb_pool.wait_closed()
        await app.state.http_client.aclose()


app = FastAPI(
    title="Clinical Co-Pilot",
    version="0.1.0",
    description="Read-only conversational agent over OpenEMR FHIR (synthetic data only).",
    lifespan=lifespan,
)


def _git_sha() -> str:
    sha = os.environ.get("COPILOT_GIT_SHA")
    if sha:
        return sha
    git_path = shutil.which("git")
    if not git_path:
        return "unknown"
    try:
        result = subprocess.run(  # noqa: S603
            [git_path, "rev-parse", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except subprocess.SubprocessError:
        return "unknown"
    return result.stdout.strip()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": _git_sha()}


@app.get("/whoami")
async def whoami(
    principal: Annotated[Principal, Depends(get_authenticated_principal)],
) -> dict[str, object]:
    """Return the authenticated principal (for debugging the auth pipeline).

    Not PHI: only the caller's own identity. Demonstrates the Phase B auth
    pipeline end-to-end (OAuth validate -> identity resolve).
    """
    return {
        "physician_id": principal.physician_id,
        "practitioner_uuid": str(principal.practitioner_uuid),
        "scopes": sorted(principal.scopes),
        "expires_at": principal.expires_at.isoformat(),
    }
