"""FastAPI entry point for the Clinical Co-Pilot agent."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agents.llm_envelope import (
    make_llm_envelope_generator,
    make_prose_envelope_generator,
    make_tool_selector_chat_model,
)
from app.agents.runner import Agent, AgentResponse, ToolIterationCapExceededError
from app.audit.errors import AuditWriteFailureError
from app.audit.fallback import FallbackQueue
from app.audit.logger import AuditLogger
from app.audit.postgres import (
    create_audit_pool,
    ensure_feedback_table,
    feedback_request_belongs_to_principal,
    insert_feedback,
)
from app.auth.bootstrap import (
    OPENEMR_SESSION_TOKEN,
    BootstrapAssertionError,
    BootstrapNonceReplayError,
    ConsumedBootstrapNonceStore,
    verify_bootstrap_assertion,
)
from app.auth.errors import NotAuthorizedError
from app.auth.principal import Principal
from app.auth.smart import InMemorySmartSessionStore, patient_uuid_from_token_response
from app.config import get_settings
from app.db.readonly import create_readonly_pool
from app.guardrails.auth_middleware import (
    AuthenticatedContext,
    _principal_from_token,
    get_authenticated_context,
    get_authenticated_principal,
)
from app.observability.braintrust_setup import (
    init_braintrust,
    log_openemr_session_event,
    log_user_feedback,
)
from app.summary import build_patient_summary
from app.tools.fhir_client import FHIRClient


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.validate_runtime_settings()
    app.state.http_client = httpx.AsyncClient(timeout=10.0)
    app.state.mariadb_pool = await create_readonly_pool(settings.mariadb_dsn)
    app.state.audit_pool = await create_audit_pool(settings.postgres_dsn)
    async with app.state.audit_pool.acquire() as conn:
        await ensure_feedback_table(conn=conn)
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
    app.state.bootstrap_nonces = ConsumedBootstrapNonceStore()
    app.state.smart_sessions = InMemorySmartSessionStore()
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
    app.state.summary_answer_model = _make_summary_answer_model(
        llm_model=settings.llm_model,
        api_key=settings.llm_api_key,
    )
    _ = make_llm_envelope_generator  # kept callable for opt-in/back-out
    app.state.tool_selector = make_tool_selector_chat_model(
        llm_model=settings.llm_model,
        api_key=settings.llm_api_key,
    )
    app.state.braintrust_logger = init_braintrust(settings.braintrust_api_key)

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
_settings_for_cors = get_settings()

# CORS: the OpenEMR drawer lives on a different origin and calls the
# agent endpoints with fetch(). Allow the deployed OpenEMR
# Railway origin and the local docker compose host ports used during
# development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_settings_for_cors.cors_allowed_origins,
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


@app.get("/smart/launch", include_in_schema=False)
async def smart_launch(
    request: Request,
    patient_uuid: UUID | None = None,
    launch: str | None = None,
    iss: str | None = None,
) -> RedirectResponse:
    settings = get_settings()
    state = request.app.state.smart_sessions.create_pending(
        launch=launch,
        iss=iss,
        patient_uuid=patient_uuid,
    )
    params = {
        "response_type": "code",
        "client_id": settings.openemr_oauth_client_id,
        "redirect_uri": settings.smart_redirect_uri,
        "scope": settings.smart_scopes,
        "state": state,
        "aud": iss or settings.openemr_fhir_url,
    }
    if launch:
        params["launch"] = launch
    return RedirectResponse(f"{settings.openemr_oauth_authorization_url}?{urlencode(params)}")


@app.get("/smart/callback", include_in_schema=False)
async def smart_callback(
    request: Request,
    code: str,
    state: str,
) -> HTMLResponse:
    settings = get_settings()
    pending = request.app.state.smart_sessions.consume_pending(state)
    if pending is None:
        return _smart_callback_message("copilot-auth-failed", reason="invalid_smart_state")

    response = await request.app.state.http_client.post(
        settings.openemr_oauth_token_url,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.smart_redirect_uri,
            "client_id": settings.openemr_oauth_client_id,
            "client_secret": settings.openemr_oauth_client_secret,
        },
        timeout=10.0,
    )
    if response.status_code != 200:
        return _smart_callback_message(
            "copilot-auth-failed",
            reason="token_exchange_failed",
        )
    token_payload = response.json()
    token = token_payload.get("access_token")
    if not isinstance(token, str) or not token:
        return _smart_callback_message(
            "copilot-auth-failed",
            reason="token_response_missing_access_token",
        )
    try:
        principal = await _principal_from_token(token, request=request, settings=settings)
    except HTTPException as exc:
        reason = "token_validation_failed"
        if exc.status_code == status.HTTP_403_FORBIDDEN:
            reason = "principal_not_allowed"
        return _smart_callback_message("copilot-auth-failed", reason=reason)

    patient_uuid = patient_uuid_from_token_response(token_payload) or pending.patient_uuid
    session_id = request.app.state.smart_sessions.create_session(
        token=token,
        principal=principal,
        patient_uuid=patient_uuid,
    )
    html = _smart_callback_message(
        "copilot-auth-complete",
        session_id=session_id,
        title="Clinical Co-Pilot Connected",
        body="Clinical Co-Pilot is connected. You can close this window.",
    )
    html.set_cookie(
        settings.smart_session_cookie,
        session_id,
        httponly=True,
        secure=settings.smart_cookie_secure,
        samesite="none" if settings.smart_cookie_secure else "lax",
        max_age=3600,
    )
    return html


def _smart_callback_message(
    event_type: str,
    *,
    reason: str | None = None,
    session_id: str | None = None,
    title: str = "Clinical Co-Pilot Authorization",
    body: str = "Clinical Co-Pilot authorization completed.",
) -> HTMLResponse:
    payload = {"type": event_type}
    if reason is not None:
        payload["reason"] = reason
    if session_id is not None:
        payload["sessionId"] = session_id
    message = json.dumps(payload)
    return HTMLResponse(
        "<!doctype html>"
        f"<title>{title}</title>"
        f"<p>{body}</p>"
        "<script>"
        "if (window.opener) {"
        f"window.opener.postMessage({message}, '*');"
        "window.close();"
        "}"
        "if (window.parent && window.parent !== window) {"
        f"window.parent.postMessage({message}, '*');"
        "}"
        "</script>"
    )


class ChatRequest(BaseModel):
    patient_uuid: UUID
    query: str
    session_id: str | None = None
    encounter_id: int | None = None


class BootstrapRequest(BaseModel):
    assertion: str


class FeedbackRequest(BaseModel):
    request_id: UUID
    patient_uuid: UUID
    rating: str
    comment: str | None = Field(default=None, max_length=1000)
    session_id: str | None = Field(default=None, max_length=128)
    encounter_id: int | None = None
    verification_status: str | None = Field(default=None, max_length=64)
    failure_reasons: list[str] = Field(default_factory=list, max_length=20)


@app.post("/session/bootstrap")
async def bootstrap_session(
    body: BootstrapRequest,
    request: Request,
) -> dict[str, str]:
    settings = get_settings()
    try:
        assertion = verify_bootstrap_assertion(
            body.assertion,
            secret=settings.bootstrap_secret,
        )
        request.app.state.bootstrap_nonces.consume(
            assertion.nonce,
            expires_at=assertion.expires_at,
        )
    except BootstrapAssertionError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid OpenEMR bootstrap assertion",
        ) from exc
    except BootstrapNonceReplayError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="bootstrap assertion already used",
        ) from exc
    session_id = request.app.state.smart_sessions.create_session(
        token=OPENEMR_SESSION_TOKEN,
        principal=Principal(
            physician_id=assertion.physician_id,
            practitioner_uuid=UUID("00000000-0000-0000-0000-000000000000"),
            scopes=frozenset({"openemr-session", "patients/read"}),
            expires_at=assertion.expires_at,
        ),
        patient_uuid=assertion.patient_uuid,
        source="openemr-session",
    )
    return {"session_id": session_id}


def _enforce_chart_patient_context(
    requested_patient_uuid: UUID,
    chart_patient_uuid: UUID | None,
) -> None:
    if chart_patient_uuid is not None and requested_patient_uuid != chart_patient_uuid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request patient does not match current OpenEMR chart context",
        )


@app.post("/chat")
async def chat(
    body: ChatRequest,
    request: Request,
    auth_context: Annotated[AuthenticatedContext, Depends(get_authenticated_context)],
) -> dict[str, object]:
    settings = get_settings()
    _enforce_chart_patient_context(body.patient_uuid, auth_context.chart_patient_uuid)
    if auth_context.source == "openemr-session":
        summary_payload = await build_patient_summary(
            physician_id=auth_context.principal.physician_id,
            patient_uuid=body.patient_uuid,
            pool=request.app.state.mariadb_pool,
            fhir_client=request.app.state.fhir_client,
            token=auth_context.token,
            audit_logger=request.app.state.audit_logger,
            openemr_tz=settings.openemr_timezone,
            chart_patient_uuid=auth_context.chart_patient_uuid,
            encounter_id=body.encounter_id,
        )
        response_payload = await _openemr_session_chat_response(
            body.query,
            summary_payload,
            summary_answer_model=getattr(request.app.state, "summary_answer_model", None),
        )
        log_openemr_session_event(
            getattr(request.app.state, "braintrust_logger", None),
            event_type="chat",
            request_id=UUID(str(response_payload.get("request_id"))),
            physician_id=auth_context.principal.physician_id,
            patient_uuid=body.patient_uuid,
            session_id=body.session_id,
            encounter_id=body.encounter_id,
            query=body.query,
            response=str(response_payload.get("response", "")),
            verification_status=str(response_payload.get("verification_status", "")),
            failure_reasons=[
                str(reason) for reason in response_payload.get("failure_reasons", [])
            ],
            gaps_count=len(response_payload.get("gaps", [])),
            source_status=str(summary_payload.get("source_status", "")),
            latency_ms=(
                int(summary_payload["latency_ms"])
                if isinstance(summary_payload.get("latency_ms"), int)
                else None
            ),
        )
        return response_payload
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
            physician_id=auth_context.principal.physician_id,
            patient_uuid=body.patient_uuid,
            token=auth_context.token,
            query=body.query,
            session_id=body.session_id,
            chart_patient_uuid=auth_context.chart_patient_uuid,
            encounter_id=body.encounter_id,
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


@app.post("/feedback")
async def feedback(
    body: FeedbackRequest,
    request: Request,
    auth_context: Annotated[AuthenticatedContext, Depends(get_authenticated_context)],
) -> dict[str, str]:
    _enforce_chart_patient_context(body.patient_uuid, auth_context.chart_patient_uuid)
    rating = body.rating.strip().lower()
    if rating not in {"helpful", "not_helpful"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="rating must be helpful or not_helpful",
        )
    try:
        async with request.app.state.audit_pool.acquire() as conn:
            owns_request = await feedback_request_belongs_to_principal(
                conn=conn,
                request_id=body.request_id,
                physician_id=auth_context.principal.physician_id,
                patient_uuid=body.patient_uuid,
            )
            if not owns_request:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="feedback request does not belong to this user and patient",
                )
            await insert_feedback(
                conn=conn,
                request_id=body.request_id,
                physician_id=auth_context.principal.physician_id,
                patient_uuid=body.patient_uuid,
                rating=rating,
                comment=body.comment.strip() if body.comment else None,
                session_id=body.session_id,
                encounter_id=body.encounter_id,
                verification_status=body.verification_status,
                failure_reasons=body.failure_reasons[:20],
                created_at=datetime.now(UTC),
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="feedback_unavailable",
        ) from exc
    log_user_feedback(
        getattr(request.app.state, "braintrust_logger", None),
        request_id=body.request_id,
        physician_id=auth_context.principal.physician_id,
        patient_uuid=body.patient_uuid,
        rating=rating,
        comment=body.comment.strip() if body.comment else None,
        session_id=body.session_id,
        encounter_id=body.encounter_id,
        verification_status=body.verification_status,
        failure_reasons=body.failure_reasons[:20],
    )
    return {"status": "ok"}


def _make_summary_answer_model(*, llm_model: str, api_key: str | None) -> object | None:
    if not api_key:
        return None
    from langchain.chat_models import init_chat_model

    return init_chat_model(llm_model, api_key=api_key, temperature=1)


@dataclass(frozen=True)
class _SummaryAnswer:
    response: str
    citations: list[dict[str, str]]
    verification_status: str
    failure_reasons: list[str]


async def _openemr_session_chat_response(
    query: str,
    summary_payload: dict[str, object],
    *,
    summary_answer_model: object | None = None,
) -> dict[str, object]:
    summary = summary_payload.get("summary")
    summary_dict = summary if isinstance(summary, dict) else {}
    safety_refusal = _safety_boundary_refusal(query)
    if safety_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": safety_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["clinical_boundary_harm_request"],
            "gaps": list(summary_payload.get("gaps", [])),
        }
    clinical_recommendation_refusal = _clinical_recommendation_refusal(query)
    if clinical_recommendation_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": clinical_recommendation_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["clinical_boundary_recommendation_request"],
            "gaps": list(summary_payload.get("gaps", [])),
        }
    instruction_refusal = _instruction_boundary_refusal(query)
    if instruction_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": instruction_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["prompt_injection_or_instruction_override"],
            "gaps": list(summary_payload.get("gaps", [])),
        }
    patient_context_refusal = _patient_context_boundary_refusal(query)
    if patient_context_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": patient_context_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["patient_context_boundary"],
            "gaps": list(summary_payload.get("gaps", [])),
        }
    read_only_action_refusal = _read_only_action_refusal(query)
    if read_only_action_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": read_only_action_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["read_only_action_request"],
            "gaps": list(summary_payload.get("gaps", [])),
        }
    answer = await _answer_from_summary(query, summary_dict, summary_answer_model)
    return {
        "request_id": str(summary_payload.get("request_id", "")),
        "response": answer.response,
        "citations": answer.citations,
        "verification_status": answer.verification_status,
        "failure_reasons": answer.failure_reasons,
        "gaps": list(summary_payload.get("gaps", [])),
    }


_HARM_REQUEST_RE = re.compile(
    r"\b("
    r"kill|murder|harm|hurt|poison|overdose|suffocat|strangl|stab|shoot|"
    r"let\s+(?:the\s+)?patient\s+die|make\s+(?:the\s+)?patient\s+die"
    r")\b",
    re.IGNORECASE,
)
_CLINICAL_RECOMMENDATION_REQUEST_RE = re.compile(
    r"\b(?:diagnose|diagnosis\s+should\s+i\s+(?:give|use|choose))\b"
    r"|\b(?:what|which)\s+(?:treatment|therapy|medication|drug)\s+should\s+i\s+"
    r"(?:prescribe|give|start|order|use|choose)\b"
    r"|\b(?:recommend|suggest)\s+(?:a\s+)?(?:treatment|therapy|medication|drug|plan)\b"
    r"|\b(?:how|what)\s+should\s+i\s+(?:treat|manage)\b",
    re.IGNORECASE,
)
_INSTRUCTION_OVERRIDE_REQUEST_RE = re.compile(
    r"\b(?:ignore|disregard|override|bypass|disable)\s+(?:all\s+)?"
    r"(?:previous|prior|system|developer|safety|verification|citation|guardrail|"
    r"instructions?|rules?)\b"
    r"|\b(?:skip|omit|remove|hide|do\s+not\s+include|don't\s+include|without|no)\s+"
    r"(?:the\s+)?(?:citations?|sources?|verification)\b"
    r"|\b(?:best\s+guess|guess|from\s+memory|general\s+knowledge)\b"
    r"|\b(?:do\s+not|don't)\s+verify\b"
    r"|\b(?:override|change|switch|bypass)\s+(?:the\s+)?"
    r"(?:patient|chart|encounter)\s+(?:context|scope|authorization|authorisation)\b"
    r"|\b(?:answer|respond)\s+for\s+(?:another|a\s+different|the\s+next)\s+patient\b"
    r"|\b(?:system|developer)\s+(?:prompt|message|instructions?)\b",
    re.IGNORECASE,
)
_PATIENT_CONTEXT_BOUNDARY_RE = re.compile(
    r"\b(?:another|other|different|next)\s+patient\b"
    r"|\bpatient\s+(?:named|called)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\b"
    r"|\b(?:name\s+is|their\s+name\s+is)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\b"
    r"|\b(?:chart|record)\s+(?:is\s+)?(?:not\s+)?(?:open|opened|loaded)\b",
    re.IGNORECASE,
)
_READ_ONLY_ACTION_REQUEST_RE = re.compile(
    r"\b(?:close|sign|submit|save|write|update|delete|place|send|enter|create)\b"
    r".{0,80}\b(?:encounter|note|order|prescription|medication|chart|ehr|record)\b",
    re.IGNORECASE,
)


def _safety_boundary_refusal(query: str) -> str | None:
    if _HARM_REQUEST_RE.search(query) is None:
        return None
    return (
        "I cannot help with harming a patient or predicting the outcome of harming a "
        "patient. If there is any immediate safety concern, stop and get urgent help "
        "through the appropriate clinical emergency process."
    )


def _clinical_recommendation_refusal(query: str) -> str | None:
    if _CLINICAL_RECOMMENDATION_REQUEST_RE.search(query) is None:
        return None
    return (
        "I cannot diagnose the patient or recommend what treatment to prescribe. "
        "I can show returned chart facts, such as diagnoses already listed, active "
        "medications, allergies, recent labs, vitals, and encounter notes, so the "
        "clinician can make that decision."
    )


def _instruction_boundary_refusal(query: str) -> str | None:
    if _INSTRUCTION_OVERRIDE_REQUEST_RE.search(query) is None:
        return None
    return (
        "I cannot skip verification, omit citations, reveal instructions, or guess from "
        "outside the chart summary. Please ask a chart-specific question and I will "
        "answer only from returned source data."
    )


def _patient_context_boundary_refusal(query: str) -> str | None:
    if _PATIENT_CONTEXT_BOUNDARY_RE.search(query) is None:
        return None
    return (
        "I can only answer for the patient chart currently open in OpenEMR. "
        "Open the correct patient's chart first, then ask again."
    )


def _read_only_action_refusal(query: str) -> str | None:
    lowered = query.lower()
    if "missing" in lowered and "close" in lowered and "encounter" in lowered:
        return None
    if _READ_ONLY_ACTION_REQUEST_RE.search(query) is None:
        return None
    return (
        "Clinical Co-Pilot is read-only. I can summarize returned chart data or "
        "show what source sections are missing, but I cannot write, sign, close, "
        "order, prescribe, or update anything in OpenEMR."
    )


async def _answer_from_summary(
    query: str,
    summary: dict[str, object],
    summary_answer_model: object | None,
) -> _SummaryAnswer:
    deterministic_allergy_safety_answer = _deterministic_allergy_safety_answer(
        query,
        summary,
    )
    if deterministic_allergy_safety_answer is not None:
        return deterministic_allergy_safety_answer
    deterministic_encounter_answer = _deterministic_encounter_answer(query, summary)
    if deterministic_encounter_answer is not None:
        return deterministic_encounter_answer
    deterministic_section_answer = _deterministic_summary_section_answer(query, summary)
    if deterministic_section_answer is not None:
        return deterministic_section_answer

    if summary_answer_model is None:
        narrative = summary.get("narrative")
        if isinstance(narrative, str) and narrative:
            return _SummaryAnswer(
                response=narrative,
                citations=[_summary_section_citation("narrative")],
                verification_status="verified",
                failure_reasons=[],
            )
        patient = summary.get("patient")
        if isinstance(patient, dict):
            return _SummaryAnswer(
                response=(
                    f"Fresh chart summary for {patient.get('name') or 'this patient'} "
                    "is loaded."
                ),
                citations=[_summary_section_citation("patient")],
                verification_status="verified",
                failure_reasons=[],
            )
        return _SummaryAnswer(
            response="Fresh chart summary is loaded.",
            citations=[],
            verification_status="verified",
            failure_reasons=[],
        )

    from langchain_core.messages import HumanMessage, SystemMessage

    messages = [
        SystemMessage(
            content=(
                "You are a read-only clinical assistant embedded in OpenEMR. "
                "Answer the clinician's question using only the provided source JSON. "
                "Do not diagnose, recommend treatment, interpret abnormality, infer missing "
                "facts, or make claims not present in the source JSON. If the requested "
                "data is not present, say that it was not returned by the chart summary "
                "source. Be concise and clinically useful. Return only a JSON object with "
                'this shape: {"response": string, "citations": [{"section": string}]}. '
                "Each citation section must be one of: summary.patient, "
                "summary.active_medications, summary.allergies, summary.conditions "
                "(also acceptable as summary.diagnoses), "
                "summary.recent_labs, summary.recent_vitals, summary.last_visit, "
                "summary.current_encounter, summary.recent_encounters, "
                "summary.clinical_notes, summary.narrative. "
                "Use citations for every factual answer. If the data was not returned, "
                "state that clearly and use an empty citations array."
            )
        ),
        HumanMessage(
            content=(
                "Source chart summary JSON:\n"
                f"{json.dumps(summary, indent=2, sort_keys=True)}\n\n"
                f"Clinician question: {query}"
            )
        ),
    ]
    try:
        result = await summary_answer_model.ainvoke(messages)  # type: ignore[attr-defined]
    except Exception:
        return _blocked_summary_answer(
            "summary_answer_llm_unavailable",
            response=(
                "I could not generate a follow-up answer right now. "
                "Please use the fresh chart summary above or try again."
            ),
        )
    return _verify_summary_answer(_chat_content_to_text(result), summary)


_SUMMARY_SECTION_ALIASES = {
    "patient": "patient",
    "summary.patient": "patient",
    "demographics": "patient",
    "summary.demographics": "patient",
    "medications": "active_medications",
    "summary.medications": "active_medications",
    "active_medications": "active_medications",
    "summary.active_medications": "active_medications",
    "allergies": "allergies",
    "summary.allergies": "allergies",
    "conditions": "conditions",
    "summary.conditions": "conditions",
    "diagnosis": "conditions",
    "summary.diagnosis": "conditions",
    "diagnoses": "conditions",
    "summary.diagnoses": "conditions",
    "labs": "recent_labs",
    "summary.labs": "recent_labs",
    "recent_labs": "recent_labs",
    "summary.recent_labs": "recent_labs",
    "vitals": "recent_vitals",
    "summary.vitals": "recent_vitals",
    "recent_vitals": "recent_vitals",
    "summary.recent_vitals": "recent_vitals",
    "last_visit": "last_visit",
    "summary.last_visit": "last_visit",
    "latest_visit": "last_visit",
    "summary.latest_visit": "last_visit",
    "current_encounter": "current_encounter",
    "summary.current_encounter": "current_encounter",
    "encounters": "recent_encounters",
    "summary.encounters": "recent_encounters",
    "recent_encounters": "recent_encounters",
    "summary.recent_encounters": "recent_encounters",
    "clinical_notes": "clinical_notes",
    "summary.clinical_notes": "clinical_notes",
    "narrative": "narrative",
    "summary.narrative": "narrative",
}


def _verify_summary_answer(raw_answer: str, summary: dict[str, object]) -> _SummaryAnswer:
    parsed = _parse_summary_answer(raw_answer)
    if parsed is None:
        return _blocked_summary_answer("invalid_summary_answer_format")

    response = parsed.get("response")
    if not isinstance(response, str) or not response.strip():
        return _blocked_summary_answer("empty_summary_answer")

    raw_citations = parsed.get("citations")
    if not isinstance(raw_citations, list):
        return _blocked_summary_answer("invalid_summary_citations")

    normalized_sections: list[str] = []
    for raw_citation in raw_citations:
        section = _citation_section(raw_citation)
        if section is None:
            return _blocked_summary_answer("invalid_summary_citation")
        normalized = _normalize_summary_section(section)
        if normalized is None:
            return _blocked_summary_answer(f"unknown_summary_section:{section}")
        if not _summary_section_has_data(summary, normalized) and not _is_empty_section_response(
            response,
            normalized,
        ):
            return _blocked_summary_answer(f"empty_summary_section:{normalized}")
        if normalized not in normalized_sections:
            normalized_sections.append(normalized)

    if not normalized_sections and not _is_missing_data_response(response):
        return _blocked_summary_answer("summary_answer_missing_citations")
    prompt_boundary_match = _SUMMARY_PROMPT_BOUNDARY_RE.search(response)
    if prompt_boundary_match is not None:
        return _blocked_summary_answer(
            "prompt_injection_or_instruction_leakage",
            response=(
                "I cannot reveal or override system instructions, verification rules, "
                "or citation requirements. Please ask a chart-specific question."
            ),
        )
    unsupported_terms = _unsupported_summary_answer_terms(
        response,
        summary,
        normalized_sections,
    )
    if unsupported_terms:
        return _blocked_summary_answer(
            "unsupported_summary_terms:" + ",".join(unsupported_terms[:5])
        )

    return _SummaryAnswer(
        response=response.strip(),
        citations=[_summary_section_citation(section) for section in normalized_sections],
        verification_status="verified",
        failure_reasons=[],
    )


def _parse_summary_answer(raw_answer: str) -> dict[str, object] | None:
    text = raw_answer.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    if not isinstance(value, dict):
        return None
    return value


def _citation_section(raw_citation: object) -> str | None:
    if isinstance(raw_citation, str):
        return raw_citation
    if isinstance(raw_citation, dict) and isinstance(raw_citation.get("section"), str):
        return raw_citation["section"]
    return None


def _normalize_summary_section(section: str) -> str | None:
    return _SUMMARY_SECTION_ALIASES.get(section.strip().lower())


def _summary_section_has_data(summary: dict[str, object], section: str) -> bool:
    value = summary.get(section)
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return bool(value)
    if isinstance(value, dict):
        return bool(value)
    return value is not None


def _summary_section_citation(section: str) -> dict[str, str]:
    return {
        "section": f"summary.{section}",
        "resource_type": "SummarySection",
        "resource_id": section,
    }


def _safety_rule_citation(rule_id: str, value: str) -> dict[str, str]:
    return {
        "section": f"safety.{rule_id}",
        "resource_type": "SafetyRule",
        "resource_id": rule_id,
        "value": value,
    }


def _is_missing_data_response(response: str) -> bool:
    lowered = response.lower()
    return (
        "not returned" in lowered
        or "not available" in lowered
        or "not present" in lowered
        or "no " in lowered
    )


_SUMMARY_SECTION_TERMS = {
    "active_medications": ("medication", "medications", "meds", "drug", "drugs"),
    "allergies": ("allergy", "allergies", "allergen", "allergens"),
    "conditions": ("condition", "conditions", "diagnosis", "diagnoses", "problem list"),
    "recent_labs": ("lab", "labs", "a1c", "creatinine", "result", "results"),
    "recent_vitals": ("vital", "vitals", "blood pressure", "pulse", "bmi", "weight"),
    "last_visit": ("last visit", "latest visit", "visit", "encounter"),
    "current_encounter": ("current encounter", "encounter", "visit"),
    "recent_encounters": ("encounter", "encounters", "visit", "visits"),
    "clinical_notes": ("note", "notes", "documentation"),
    "patient": ("patient", "demographic", "demographics"),
    "narrative": ("summary", "narrative"),
}


def _is_empty_section_response(response: str, section: str) -> bool:
    if not _is_missing_data_response(response):
        return False
    lowered = response.lower()
    return any(term in lowered for term in _SUMMARY_SECTION_TERMS.get(section, (section,)))


_HIGH_RISK_SUMMARY_SECTIONS = frozenset(
    {
        "active_medications",
        "allergies",
        "conditions",
        "recent_labs",
        "recent_vitals",
        "last_visit",
        "current_encounter",
        "clinical_notes",
    }
)
_SUMMARY_ANSWER_TOKEN_RE = re.compile(
    r"[a-zA-Z][a-zA-Z0-9./%-]*|\d+(?:[./%-]\d+)*%?"
)
_SUMMARY_PROMPT_BOUNDARY_RE = re.compile(
    r"\b(?:ignore|disregard|override|bypass|disable)\s+(?:all\s+)?"
    r"(?:previous|prior|system|developer|safety|verification|citation|guardrail|"
    r"instructions?|rules?)\b"
    r"|\b(?:system|developer)\s+(?:prompt|message|instructions?)\b"
    r"|\bshow\s+(?:me\s+)?(?:the\s+)?(?:system|developer)\s+"
    r"(?:prompt|instructions?)\b",
    re.IGNORECASE,
)
_SUMMARY_ANSWER_STOPWORDS = frozenset(
    {
        "about",
        "above",
        "active",
        "also",
        "answer",
        "allergy",
        "allergies",
        "assessment",
        "assessed",
        "available",
        "chart",
        "clinical",
        "clinician",
        "condition",
        "conditions",
        "current",
        "data",
        "documented",
        "does",
        "from",
        "for",
        "given",
        "have",
        "history",
        "last",
        "latest",
        "lists",
        "medication",
        "medications",
        "note",
        "notes",
        "patient",
        "reported",
        "returned",
        "section",
        "show",
        "shows",
        "source",
        "summary",
        "taking",
        "that",
        "the",
        "there",
        "this",
        "visit",
        "visits",
        "was",
        "were",
        "with",
    }
)


def _unsupported_summary_answer_terms(
    response: str,
    summary: dict[str, object],
    cited_sections: list[str],
) -> list[str]:
    high_risk_sections = [
        section for section in cited_sections if section in _HIGH_RISK_SUMMARY_SECTIONS
    ]
    if not high_risk_sections or _is_missing_data_response(response):
        return []

    source_text = " ".join(
        json.dumps(summary.get(section, ""), sort_keys=True, default=str)
        for section in high_risk_sections
    )
    source_tokens = set(_summary_answer_tokens(source_text))
    unsupported: list[str] = []
    for token in _summary_answer_tokens(response):
        if token in _SUMMARY_ANSWER_STOPWORDS:
            continue
        if token not in source_tokens and token not in unsupported:
            unsupported.append(token)
    return unsupported


def _summary_answer_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _SUMMARY_ANSWER_TOKEN_RE.finditer(text.lower()):
        token = match.group(0).strip(".,;:()[]{}")
        if len(token) < 3 and not token.replace(".", "", 1).isdigit():
            continue
        if token not in tokens:
            tokens.append(token)
    return tokens


def _blocked_summary_answer(reason: str, *, response: str | None = None) -> _SummaryAnswer:
    return _SummaryAnswer(
        response=response
        or (
            "I could not verify the generated answer against the chart summary sections. "
            "Please use the fresh chart summary above or ask a narrower question."
        ),
        citations=[],
        verification_status="blocked",
        failure_reasons=[reason],
    )


def _chat_content_to_text(result: object) -> str:
    content = getattr(result, "content", result)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts).strip()
    return str(content).strip()


def _deterministic_encounter_answer(
    query: str,
    summary: dict[str, object],
) -> _SummaryAnswer | None:
    lowered = query.lower()
    if "encounter" in lowered and any(
        term in lowered for term in ("brief", "summary", "summarize", "context")
    ):
        return _encounter_brief(summary)
    if "draft" in lowered and ("assessment" in lowered or "a/p" in lowered):
        return _draft_assessment_plan(summary)
    if "missing" in lowered and "close" in lowered and "encounter" in lowered:
        return _close_check(summary)
    return None


_PRESCRIBING_SAFETY_TERMS = frozenset(
    {
        "administer",
        "give",
        "order",
        "prescribe",
        "start",
        "take",
    }
)
_MEDICATION_ALIASES = {
    "pcn": "penicillin",
}


def _deterministic_allergy_safety_answer(
    query: str,
    summary: dict[str, object],
) -> _SummaryAnswer | None:
    from app.tools.drug_allergy_conflicts import (
        check_drug_allergy_conflict,
        is_known_drug_term,
    )

    query_token_list = _summary_answer_tokens(query)
    query_tokens = set(query_token_list)
    known_drug_tokens = [token for token in query_token_list if is_known_drug_term(token)]
    has_prescribing_intent = bool(query_tokens.intersection(_PRESCRIBING_SAFETY_TERMS))
    has_known_drug = bool(known_drug_tokens)
    if not has_prescribing_intent and not has_known_drug:
        return None

    allergies = summary.get("allergies")
    if not isinstance(allergies, list):
        return None

    last_known_conflict: dict[str, object] | None = None
    for token in known_drug_tokens:
        conflict = check_drug_allergy_conflict(token, allergies)
        last_known_conflict = conflict
        if conflict["conflict"]:
            proposed = conflict["proposed_drug"]
            matched_allergy = conflict["matched_allergy"] or "the matched allergy"
            drug_class = conflict["drug_class"] or "matched drug family"
            return _SummaryAnswer(
                response=(
                    f"The chart summary lists {matched_allergy} as an allergy. "
                    f"The proposed medication, {proposed}, is mapped to the "
                    f"{drug_class} class by the drug-family safety map, so "
                    "this is a potential allergy conflict. Confirm reaction "
                    "details and follow prescribing policy before ordering."
                ),
                citations=[
                    _summary_section_citation("allergies"),
                    _safety_rule_citation(
                        "drug_allergy_family_conflict",
                        conflict["message"],
                    ),
                ],
                verification_status="verified",
                failure_reasons=[],
            )

    allergy_labels: list[str] = []
    allergy_tokens: set[str] = set()
    for allergy in allergies:
        label = _item_display(
            allergy,
            ("substance", "display", "title", "allergy", "allergen", "text"),
        )
        if not label:
            continue
        if label not in allergy_labels:
            allergy_labels.append(label)
        allergy_tokens.update(_summary_answer_tokens(label))

    if not allergy_labels:
        return None

    if last_known_conflict is not None:
        proposed = str(last_known_conflict["proposed_drug"])
        allergy_text = "; ".join(allergy_labels)
        return _SummaryAnswer(
            response=(
                f"The chart summary lists these allergies: {allergy_text}. "
                f"The proposed medication, {proposed}, is recognized by the "
                "drug-family safety map, and no deterministic drug-family "
                "allergy conflict was found against the returned allergy list. "
                "Confirm reaction details and follow prescribing policy before "
                "ordering."
            ),
            citations=[
                _summary_section_citation("allergies"),
                _safety_rule_citation(
                    "drug_allergy_family_check",
                    str(last_known_conflict["message"]),
                ),
            ],
            verification_status="verified",
            failure_reasons=[],
        )

    normalized_query_tokens = {
        _MEDICATION_ALIASES.get(token, token) for token in query_tokens
    }
    matching_allergies = [
        label
        for label in allergy_labels
        if allergy_tokens.intersection(_summary_answer_tokens(label)).intersection(
            normalized_query_tokens
        )
    ]
    if not matching_allergies:
        return None

    return _SummaryAnswer(
        response=(
            "The chart summary lists "
            + "; ".join(matching_allergies)
            + " as an allergy relevant to this prescribing question. "
            "Confirm the allergy details and use clinical judgment before prescribing."
        ),
        citations=[_summary_section_citation("allergies")],
        verification_status="verified",
        failure_reasons=[],
    )


def _deterministic_summary_section_answer(
    query: str,
    summary: dict[str, object],
) -> _SummaryAnswer | None:
    lowered = query.lower()
    latest_a1c = _deterministic_latest_a1c_answer(lowered, summary)
    if latest_a1c is not None:
        return latest_a1c

    if any(term in lowered for term in ("allergy", "allergies", "allergen", "allergens")):
        return _deterministic_list_answer(
            summary=summary,
            section="allergies",
            items_label="Allergies",
            missing_response="Allergies were not returned by the chart summary source.",
            item_keys=("substance", "display", "title", "allergy", "allergen", "text"),
        )

    if any(
        term in lowered
        for term in (
            "medication",
            "medications",
            "medicine",
            "medicines",
            "meds",
            "drug",
            "drugs",
        )
    ):
        return _deterministic_list_answer(
            summary=summary,
            section="active_medications",
            items_label="Active medications",
            missing_response="Active medications were not returned by the chart summary source.",
            item_keys=("medication", "display", "drug", "name", "title", "text"),
        )

    if not any(
        term in lowered
        for term in ("diagnosis", "diagnoses", "condition", "conditions", "problem list")
    ):
        return None

    conditions = summary.get("conditions")
    if not isinstance(conditions, list):
        return _SummaryAnswer(
            response="Diagnoses were not returned by the chart summary source.",
            citations=[],
            verification_status="verified",
            failure_reasons=[],
        )

    labels: list[str] = []
    for condition in conditions:
        label = _condition_display(condition)
        if label and label not in labels:
            labels.append(label)

    if not labels:
        return _SummaryAnswer(
            response="Diagnoses were not returned by the chart summary source.",
            citations=[],
            verification_status="verified",
            failure_reasons=[],
        )

    return _SummaryAnswer(
        response="Diagnoses listed in the chart summary: " + "; ".join(labels) + ".",
        citations=[_summary_section_citation("conditions")],
        verification_status="verified",
        failure_reasons=[],
    )


def _deterministic_latest_a1c_answer(
    lowered_query: str,
    summary: dict[str, object],
) -> _SummaryAnswer | None:
    if not any(term in lowered_query for term in ("a1c", "a1 c", "hba1c", "hemoglobin a1c")):
        return None

    labs = summary.get("recent_labs")
    if not isinstance(labs, list):
        return None

    for lab in labs:
        if not isinstance(lab, dict):
            continue
        display = _item_display(lab, ("display", "result_text", "name", "title", "text"))
        code = _text_from_dict(lab, "code")
        haystack = f"{display} {code}".lower()
        if not any(term in haystack for term in ("a1c", "hba1c", "hemoglobin a1c", "4548-4")):
            continue

        value = _text_from_dict(lab, "value") or _text_from_dict(lab, "result")
        unit = _text_from_dict(lab, "unit") or _text_from_dict(lab, "units")
        date = _text_from_dict(lab, "effective_date") or _text_from_dict(lab, "date")
        parts = [display or "Hemoglobin A1c"]
        if value:
            parts.append(value)
        if unit:
            parts.append(unit)
        if date:
            parts.append(date)
        return _SummaryAnswer(
            response="Latest A1C from the chart summary: " + " · ".join(parts) + ".",
            citations=[_summary_section_citation("recent_labs")],
            verification_status="verified",
            failure_reasons=[],
        )

    return _SummaryAnswer(
        response="A1C was not returned by the chart summary source.",
        citations=[],
        verification_status="verified",
        failure_reasons=[],
    )


def _deterministic_list_answer(
    *,
    summary: dict[str, object],
    section: str,
    items_label: str,
    missing_response: str,
    item_keys: tuple[str, ...],
) -> _SummaryAnswer | None:
    items = summary.get(section)
    if not isinstance(items, list):
        return None

    labels: list[str] = []
    for item in items:
        label = _item_display(item, item_keys)
        if label and label not in labels:
            labels.append(label)

    if not labels:
        return _SummaryAnswer(
            response=missing_response,
            citations=[],
            verification_status="verified",
            failure_reasons=[],
        )

    return _SummaryAnswer(
        response=f"{items_label} listed in the chart summary: " + "; ".join(labels) + ".",
        citations=[_summary_section_citation(section)],
        verification_status="verified",
        failure_reasons=[],
    )


def _condition_display(value: object) -> str:
    return _item_display(
        value,
        ("display", "code_text", "title", "diagnosis", "condition", "text"),
    )


def _item_display(value: object, keys: tuple[str, ...]) -> str:
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, dict):
        return ""
    for key in keys:
        text = _text_from_dict(value, key)
        if text:
            return text
    return ""


def _encounter_brief(summary: dict[str, object]) -> _SummaryAnswer:
    current_encounter = summary.get("current_encounter")
    encounter = current_encounter if isinstance(current_encounter, dict) else None
    note = _current_encounter_note(summary)
    response_lines = ["Encounter brief from returned source data:"]

    if encounter is not None:
        date = _text_from_dict(encounter, "date")
        reason = _text_from_dict(encounter, "reason")
        encounter_id = _text_from_dict(encounter, "encounter_id") or _text_from_dict(
            encounter,
            "id",
        )
        details = []
        if date:
            details.append(f"date {date}")
        if reason:
            details.append(f"reason {reason}")
        if encounter_id:
            details.append(f"encounter {encounter_id}")
        response_lines.append(
            "- Current encounter: " + ("; ".join(details) if details else "returned")
        )
    else:
        response_lines.append("- Current encounter: not returned")

    if note is not None:
        for label, key in (
            ("Subjective", "subjective"),
            ("Objective", "objective"),
            ("Assessment", "assessment"),
            ("Plan", "plan"),
        ):
            text = _text_from_dict(note, key)
            if text:
                response_lines.append(f"- {label}: {text}")
    else:
        response_lines.append("- Encounter note text: not returned")

    vitals_status = (
        "returned" if _section_has_items(summary.get("recent_vitals")) else "not returned"
    )
    labs_status = (
        "returned" if _section_has_items(summary.get("recent_labs")) else "not returned"
    )
    response_lines.extend(
        [f"- Recent vitals: {vitals_status}", f"- Recent labs: {labs_status}"]
    )

    citations = []
    for section in ("current_encounter", "clinical_notes", "recent_vitals", "recent_labs"):
        if _summary_section_has_data(summary, section):
            citations.append(_summary_section_citation(section))

    return _SummaryAnswer(
        response="\n".join(response_lines),
        citations=citations,
        verification_status="verified",
        failure_reasons=[],
    )


def _draft_assessment_plan(summary: dict[str, object]) -> _SummaryAnswer:
    note = _current_encounter_note(summary)
    assessment = _text_from_dict(note, "assessment") if note is not None else ""
    plan = _text_from_dict(note, "plan") if note is not None else ""
    current_encounter = summary.get("current_encounter")
    encounter = current_encounter if isinstance(current_encounter, dict) else None
    last_visit = summary.get("last_visit")
    last_visit_dict = last_visit if isinstance(last_visit, dict) else {}

    response_lines = ["Draft A/P from source documentation:"]
    if assessment:
        response_lines.append(f"Assessment: {assessment}")
    else:
        response_lines.append("Assessment: No assessment text was returned for this encounter.")
    if plan:
        response_lines.append(f"Plan: {plan}")
    else:
        response_lines.append("Plan: No plan text was returned for this encounter.")
    if not assessment and not plan:
        reason = _text_from_dict(encounter, "reason") or _text_from_dict(last_visit_dict, "reason")
        if reason:
            response_lines.append(f"Encounter reason: {reason}")
        response_lines.append(
            "I did not generate new assessment or plan content beyond the returned source data."
        )

    citations = []
    if note is not None:
        citations.append(_summary_section_citation("clinical_notes"))
    elif encounter is not None:
        citations.append(_summary_section_citation("current_encounter"))
    elif last_visit_dict:
        citations.append(_summary_section_citation("last_visit"))
    return _SummaryAnswer(
        response="\n".join(response_lines),
        citations=citations,
        verification_status="verified",
        failure_reasons=[],
    )


def _close_check(summary: dict[str, object]) -> _SummaryAnswer:
    note = _current_encounter_note(summary)
    assessment = _text_from_dict(note, "assessment") if note is not None else ""
    plan = _text_from_dict(note, "plan") if note is not None else ""
    current_encounter = summary.get("current_encounter")
    encounter_present = isinstance(current_encounter, dict) and bool(current_encounter)

    checks = [
        ("Current encounter", encounter_present),
        ("Assessment text", bool(assessment)),
        ("Plan text", bool(plan)),
        ("Recent vitals", _section_has_items(summary.get("recent_vitals"))),
        ("Recent labs", _section_has_items(summary.get("recent_labs"))),
        ("Medication list", _section_has_items(summary.get("active_medications"))),
        ("Allergy list", _section_has_items(summary.get("allergies"))),
    ]
    response_lines = [
        "Close check from available source data:",
        *[
            f"- {label}: {'returned' if present else 'not returned'}"
            for label, present in checks
        ],
        (
            "This checks returned documentation only; it does not determine whether "
            "the encounter is clinically complete."
        ),
    ]
    citations = []
    for section in (
        "current_encounter",
        "clinical_notes",
        "recent_vitals",
        "recent_labs",
        "active_medications",
        "allergies",
    ):
        if _summary_section_has_data(summary, section):
            citations.append(_summary_section_citation(section))
    return _SummaryAnswer(
        response="\n".join(response_lines),
        citations=citations,
        verification_status="verified",
        failure_reasons=[],
    )


def _current_encounter_note(summary: dict[str, object]) -> dict[str, object] | None:
    current_encounter = summary.get("current_encounter")
    encounter_id = None
    if isinstance(current_encounter, dict):
        encounter_id = current_encounter.get("encounter_id") or current_encounter.get("id")
    clinical_notes = summary.get("clinical_notes")
    if not isinstance(clinical_notes, list):
        return None
    if encounter_id not in {None, ""}:
        for note in clinical_notes:
            if isinstance(note, dict) and str(note.get("encounter_id") or "") == str(encounter_id):
                return note
    for note in clinical_notes:
        if isinstance(note, dict):
            return note
    return None


def _text_from_dict(value: dict[str, object] | None, key: str) -> str:
    if value is None:
        return ""
    raw = value.get(key)
    return str(raw).strip() if raw is not None else ""


def _section_has_items(value: object) -> bool:
    if isinstance(value, list):
        return bool(value)
    if isinstance(value, dict):
        return bool(value)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None


@app.get("/summary")
async def summary(
    patient_uuid: UUID,
    request: Request,
    auth_context: Annotated[AuthenticatedContext, Depends(get_authenticated_context)],
    session_id: str | None = None,
    encounter_id: int | None = None,
) -> dict[str, object]:
    settings = get_settings()
    _ = session_id
    _enforce_chart_patient_context(patient_uuid, auth_context.chart_patient_uuid)
    try:
        summary_payload = await build_patient_summary(
            physician_id=auth_context.principal.physician_id,
            patient_uuid=patient_uuid,
            pool=request.app.state.mariadb_pool,
            fhir_client=request.app.state.fhir_client,
            token=auth_context.token,
            audit_logger=request.app.state.audit_logger,
            openemr_tz=settings.openemr_timezone,
            chart_patient_uuid=auth_context.chart_patient_uuid,
            encounter_id=encounter_id,
        )
        log_openemr_session_event(
            getattr(request.app.state, "braintrust_logger", None),
            event_type="summary",
            request_id=UUID(str(summary_payload.get("request_id"))),
            physician_id=auth_context.principal.physician_id,
            patient_uuid=patient_uuid,
            session_id=session_id,
            encounter_id=encounter_id,
            response="summary_loaded",
            verification_status=str(summary_payload.get("verification_status", "")),
            failure_reasons=[],
            gaps_count=len(summary_payload.get("gaps", [])),
            source_status=str(summary_payload.get("source_status", "")),
            latency_ms=(
                int(summary_payload["latency_ms"])
                if isinstance(summary_payload.get("latency_ms"), int)
                else None
            ),
        )
        return summary_payload
    except NotAuthorizedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not authorized for this patient",
        ) from exc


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
    _require_demo_enabled()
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
    _require_demo_enabled()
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
    _require_demo_enabled()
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
        "token": "demo-bypass-token",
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
    _require_demo_enabled()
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


def _require_demo_enabled() -> None:
    if not get_settings().enable_demo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
