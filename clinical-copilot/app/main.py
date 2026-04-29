"""FastAPI entry point for the Clinical Co-Pilot agent."""

from __future__ import annotations

import os
import shutil
import subprocess

from fastapi import FastAPI

app = FastAPI(
    title="Clinical Co-Pilot",
    version="0.1.0",
    description="Read-only conversational agent over OpenEMR FHIR (synthetic data only).",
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
