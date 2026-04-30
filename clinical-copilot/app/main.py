"""FastAPI entry point for the Clinical Co-Pilot agent."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.agents.llm_envelope import (
    make_llm_envelope_generator,
    make_prose_envelope_generator,
    make_tool_selector_chat_model,
)
from app.agents.runner import Agent, AgentResponse, ToolIterationCapExceededError
from app.audit.errors import AuditWriteFailureError
from app.audit.fallback import FallbackQueue
from app.audit.logger import AuditLogger
from app.audit.postgres import create_audit_pool
from app.auth.errors import NotAuthorizedError
from app.auth.principal import Principal
from app.config import get_settings
from app.db.readonly import create_readonly_pool
from app.guardrails.auth_middleware import get_authenticated_principal
from app.observability.braintrust_setup import init_braintrust
from app.tools.fhir_client import FHIRClient


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    app.state.http_client = httpx.AsyncClient(timeout=10.0)
    app.state.mariadb_pool = await create_readonly_pool(settings.mariadb_dsn)
    app.state.audit_pool = await create_audit_pool(settings.postgres_dsn)
    fallback_key = settings.fallback_queue_key
    if not fallback_key:
        # In dev without an explicit Fernet key, generate one per-process. The
        # fallback queue is on a container-local volume; production deploys
        # must inject COPILOT_FALLBACK_QUEUE_KEY for cross-restart durability.
        from cryptography.fernet import Fernet

        fallback_key = Fernet.generate_key().decode()
    app.state.fallback_queue = FallbackQueue(settings.fallback_queue_path, fallback_key)
    app.state.audit_logger = AuditLogger(
        pool=app.state.audit_pool, fallback=app.state.fallback_queue
    )
    app.state.fhir_client = FHIRClient(settings.openemr_fhir_url, app.state.http_client)
    # Prose generator: LLM emits plain English; citations are built
    # server-side by matching tokens against captured tool data. ~30%
    # faster than schema-enforced structured output, same safety
    # properties (the verifier still blocks anything we can't match).
    # Set to ``make_llm_envelope_generator`` if you need the previous
    # JSON-schema-enforced behavior.
    app.state.envelope_generator = make_prose_envelope_generator(
        llm_model=settings.llm_model,
        api_key=settings.llm_api_key,
    )
    _ = make_llm_envelope_generator  # kept callable for opt-in/back-out
    app.state.tool_selector = make_tool_selector_chat_model(
        llm_model=settings.llm_model,
        api_key=settings.llm_api_key,
    )
    init_braintrust(settings.braintrust_api_key)

    # H.4: long-lived AsyncSqliteSaver for multi-turn conversation state.
    # Held open for the lifetime of the app; the SQLite file lives on the
    # same Docker volume as the audit fallback queue.
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    checkpointer_cm = AsyncSqliteSaver.from_conn_string(settings.checkpointer_path)
    app.state.checkpointer = await checkpointer_cm.__aenter__()
    app.state._checkpointer_cm = checkpointer_cm
    try:
        yield
    finally:
        await checkpointer_cm.__aexit__(None, None, None)
        await app.state.audit_pool.close()
        app.state.mariadb_pool.close()
        await app.state.mariadb_pool.wait_closed()
        await app.state.http_client.aclose()


app = FastAPI(
    title="Clinical Co-Pilot",
    version="0.1.0",
    description="Read-only conversational agent over OpenEMR FHIR (synthetic data only).",
    lifespan=lifespan,
)

# CORS: the OpenEMR drawer lives on a different origin and calls the
# agent's /demo/* endpoints with fetch(). Allow the deployed OpenEMR
# Railway origin and the local docker compose host ports used during
# development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://openemr-production-7eba.up.railway.app",
        "http://localhost:8300",
        "https://localhost:9300",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

# H.6: static assets for /demo. The directory ships in the wheel under
# app/static/ so it's available regardless of CWD.
_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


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


class ChatRequest(BaseModel):
    patient_uuid: UUID
    query: str
    session_id: str | None = None


@app.post("/chat")
async def chat(
    body: ChatRequest,
    request: Request,
    principal: Annotated[Principal, Depends(get_authenticated_principal)],
    authorization: Annotated[str, Header()],
) -> dict[str, object]:
    settings = get_settings()
    token = authorization.split(maxsplit=1)[1].strip()
    agent = Agent(
        pool=request.app.state.mariadb_pool,
        fhir_client=request.app.state.fhir_client,
        audit_logger=request.app.state.audit_logger,
        openemr_tz=settings.openemr_timezone,
        envelope_generator=request.app.state.envelope_generator,
        tool_selector=request.app.state.tool_selector,
        tool_iteration_cap=settings.tool_iteration_cap,
        checkpointer=request.app.state.checkpointer,
    )
    try:
        result: AgentResponse = await agent.run(
            physician_id=principal.physician_id,
            patient_uuid=body.patient_uuid,
            token=token,
            query=body.query,
            session_id=body.session_id,
        )
    except NotAuthorizedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not authorized for this patient",
        ) from exc
    except ToolIterationCapExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="tool_iteration_cap_exceeded",
        ) from exc
    except AuditWriteFailureError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="audit_unavailable",
        ) from exc
    return {
        "request_id": str(result.request_id),
        "response": result.response,
        "citations": result.citations,
        "verification_status": result.verification_status.value,
        "failure_reasons": list(result.failure_reasons),
        "gaps": [dict(g) for g in result.gaps],
    }


# ---------------------------------------------------------------------------
# /demo — DEV-ONLY chat UI (BUILD_PLAN §H.6).
#
# Bypasses OAuth introspection and runs the agent against synthetic FHIR
# data. Hardcoded physician_id=6. Not for production.
# ---------------------------------------------------------------------------

_DEMO_PHYSICIAN_ID = 6


@app.get("/demo", include_in_schema=False)
async def demo_page() -> FileResponse:
    """Serve the demo HTML page."""
    return FileResponse(os.path.join(_STATIC_DIR, "demo.html"))


@app.get("/demo/panel", include_in_schema=False)
async def demo_panel(request: Request) -> dict[str, object]:
    """Return physician 6's panel (pid, uuid) for the patient picker.

    The ``copilot_readonly`` MariaDB user only has SELECT on
    ``patient_data(pid, uuid, providerID)`` (least-privilege per
    BUILD_PLAN §C.5), so the demo dropdown labels patients by pid +
    short-uuid prefix rather than name. Real clinical metadata flows
    through FHIR — which is what the demo shows once a patient is
    selected and the agent fetches ``get_patient_summary``.
    """
    pool = request.app.state.mariadb_pool
    panel: list[dict[str, str | int]] = []
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT pid, uuid FROM patient_data WHERE providerID = %s " "ORDER BY pid LIMIT 50",
            (_DEMO_PHYSICIAN_ID,),
        )
        rows = await cur.fetchall()
    for pid, uuid_bytes in rows:
        if uuid_bytes is None:
            continue
        uuid_str = str(UUID(bytes=bytes(uuid_bytes)))
        panel.append(
            {
                "pid": int(pid),
                "patient_uuid": uuid_str,
                "label": f"Patient #{pid}  ·  {uuid_str[:8]}…",
            }
        )
    return {"panel": panel, "physician_id": _DEMO_PHYSICIAN_ID}


@app.get("/demo/patient-record", include_in_schema=False)
async def demo_patient_record(patient_uuid: UUID, request: Request) -> dict[str, object]:
    """Return a patient's chart-card data (no LLM, no agent pipeline).

    Renders the left-pane "patient record" view in the demo UI: the FHIR
    facts the chart would display in OpenEMR — demographics, active
    medications, allergies, recent labs, vitals — without any agent
    synthesis. Calls the Phase D tools directly against the synthetic
    FHIR client so the data shown matches what the chat agent will see
    when it's asked about this patient.
    """
    from app.demo_fhir import DemoSyntheticFHIRClient
    from app.tools.allergies import get_allergies
    from app.tools.lab_results import get_lab_results
    from app.tools.medications import get_medications
    from app.tools.patient_summary import get_patient_summary
    from app.tools.vitals import get_vitals

    fhir_client = DemoSyntheticFHIRClient(patient_uuid)
    deps: dict[str, object] = {
        "physician_id": _DEMO_PHYSICIAN_ID,
        "patient_uuid": patient_uuid,
        "pool": request.app.state.mariadb_pool,
        "fhir_client": fhir_client,
        "token": "demo-bypass-token",  # noqa: S106 — synthetic client ignores tokens
        "audit_logger": request.app.state.audit_logger,
        "request_id": uuid4(),
        "openemr_tz": get_settings().openemr_timezone,
    }
    patient = await get_patient_summary(**deps)  # type: ignore[arg-type]
    medications = await get_medications(**deps)  # type: ignore[arg-type]
    allergies = await get_allergies(**deps)  # type: ignore[arg-type]
    labs = await get_lab_results(**deps)  # type: ignore[arg-type]
    vitals = await get_vitals(**deps)  # type: ignore[arg-type]
    return {
        "patient": dict(patient) if patient else None,
        "medications": [dict(m) for m in medications],
        "allergies": [dict(a) for a in allergies],
        "labs": [dict(o) for o in labs],
        "vitals": [dict(v) for v in vitals],
    }


class DemoChatRequest(BaseModel):
    patient_uuid: UUID
    query: str
    session_id: str | None = None


@app.post("/demo/chat", include_in_schema=False)
async def demo_chat(body: DemoChatRequest, request: Request) -> dict[str, object]:
    """Run the agent against synthetic FHIR data with a hardcoded physician.

    DEV-ONLY: skips OAuth introspection, swaps in ``DemoSyntheticFHIRClient``
    so no live OpenEMR FHIR call is made. The LLM (when configured) and
    every guardrail/audit/checkpointer path runs end-to-end.

    Demo authorization model: a physician can view any patient in the
    clinic, not only their assigned panel. Pre-warm the authz cache with
    every ``patient_data.pid`` so the per-tool ``is_authorized_by_uuid``
    checks all pass for the hardcoded demo physician.
    """
    from app.auth.authorize import _AUTHZ_CACHE, _AUTHZ_CACHE_LOCK, today_in_openemr_tz
    from app.demo_fhir import DemoSyntheticFHIRClient

    settings = get_settings()
    pool = request.app.state.mariadb_pool
    today_d = today_in_openemr_tz(settings.openemr_timezone)
    async with pool.acquire() as conn, conn.cursor() as cur:
        await cur.execute("SELECT pid FROM patient_data")
        rows = await cur.fetchall()
    all_pids = frozenset(int(r[0]) for r in rows)
    async with _AUTHZ_CACHE_LOCK:
        _AUTHZ_CACHE[(_DEMO_PHYSICIAN_ID, today_d)] = all_pids

    fhir_client = DemoSyntheticFHIRClient(body.patient_uuid)
    agent = Agent(
        pool=request.app.state.mariadb_pool,
        # DemoSyntheticFHIRClient is duck-typed against FHIRClient — same
        # async ``read`` / ``search`` shape — so the runtime works fine.
        # Type stub mismatch only.
        fhir_client=fhir_client,  # type: ignore[arg-type]
        audit_logger=request.app.state.audit_logger,
        openemr_tz=settings.openemr_timezone,
        envelope_generator=request.app.state.envelope_generator,
        tool_selector=request.app.state.tool_selector,
        tool_iteration_cap=settings.tool_iteration_cap,
        checkpointer=request.app.state.checkpointer,
    )
    try:
        result = await agent.run(
            physician_id=_DEMO_PHYSICIAN_ID,
            patient_uuid=body.patient_uuid,
            token="demo-bypass-token",  # noqa: S106 — synthetic FHIR client ignores tokens
            query=body.query,
            session_id=body.session_id,
        )
    except NotAuthorizedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="patient not found in this clinic",
        ) from exc
    except ToolIterationCapExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="tool_iteration_cap_exceeded",
        ) from exc
    return {
        "request_id": str(result.request_id),
        "response": result.response,
        "citations": result.citations,
        "verification_status": result.verification_status.value,
        "failure_reasons": list(result.failure_reasons),
        "gaps": [dict(g) for g in result.gaps],
    }
