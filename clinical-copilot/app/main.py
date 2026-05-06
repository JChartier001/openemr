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
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agents.llm_envelope import (
    make_llm_envelope_generator,
    make_prose_envelope_generator,
    make_tool_selector_chat_model,
)
from app.agents.runner import Agent, AgentResponse, ToolIterationCapExceededError
from app.agents.supervisor import route_request
from app.audit.errors import AuditWriteFailureError
from app.audit.fallback import FallbackQueue
from app.audit.logger import AuditLogger
from app.audit.postgres import (
    create_audit_pool,
    ensure_feedback_table,
    feedback_request_belongs_to_principal,
    insert_feedback,
)
from app.auth.authorize import reset_embedded_chart_patient, set_embedded_chart_patient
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
from app.config import Settings, get_settings
from app.db.readonly import create_readonly_pool
from app.extraction.cache import ensure_extractions_table
from app.extraction.normalize import UnsupportedFormatError, normalize_to_images
from app.extraction.strategy import DocType
from app.extraction.vlm_extractor import ExtractionUnavailableError, VisionExtractor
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
from app.privacy.phi_scrubber import configure_phi_scrubber
from app.rag.retriever import retrieve_guideline_evidence
from app.summary import build_patient_summary
from app.tools.attach_and_extract import (
    DocumentUnavailableError,
    attach_and_extract,
    fetch_document_binary,
)
from app.tools.document_selection import select_document_extractions_for_query
from app.tools.documents import DocumentEntry, get_recent_documents
from app.tools.fhir_client import FHIRClient


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.validate_runtime_settings()
    configure_phi_scrubber(name_list=settings.phi_name_list)
    app.state.http_client = httpx.AsyncClient(timeout=10.0)
    app.state.mariadb_pool = await create_readonly_pool(settings.mariadb_dsn)
    app.state.audit_pool = await create_audit_pool(settings.postgres_dsn)
    async with app.state.audit_pool.acquire() as conn:
        await ensure_feedback_table(conn=conn)
        await ensure_extractions_table(conn=conn)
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
    app.state.document_extractor = (
        VisionExtractor(
            model=settings.vlm_model or settings.llm_model,
            api_key=settings.llm_api_key,
            detail=settings.vlm_detail,
        )
        if settings.llm_api_key
        else None
    )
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


class DocumentExtractRequest(BaseModel):
    patient_uuid: UUID
    document_reference_id: str
    doc_type: DocType
    force: bool = False


class GuidelineSearchRequest(BaseModel):
    query: str
    patient_uuid: UUID | None = None
    limit: int = Field(default=5, ge=1, le=10)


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
        guideline_evidence: list[dict[str, object]] = []
        if _guideline_evidence_requested(body.query):
            request_id = _request_id_from_payload(summary_payload)
            try:
                async with request.app.state.audit_pool.acquire() as conn:
                    guideline_evidence = await retrieve_guideline_evidence(
                        query=_guideline_retrieval_query(body.query),
                        corpus_path=settings.guideline_corpus_path,
                        conn=conn,
                        audit_logger=request.app.state.audit_logger,
                        request_id=request_id,
                        physician_id=auth_context.principal.physician_id,
                        patient_uuid=body.patient_uuid,
                    )
            except Exception as exc:
                _append_openemr_session_gap(
                    summary_payload,
                    section="guidelines",
                    reason=f"retrieve_guideline_evidence:{exc.__class__.__name__}",
                )
        document_extractions = await _openemr_session_document_extractions(
            query=body.query,
            patient_uuid=body.patient_uuid,
            request=request,
            settings=settings,
            auth_context=auth_context,
            summary_payload=summary_payload,
        )
        response_payload = await _openemr_session_chat_response(
            body.query,
            summary_payload,
            summary_answer_model=getattr(request.app.state, "summary_answer_model", None),
            guideline_evidence=guideline_evidence,
            document_extractions=document_extractions,
        )
        response_failure_reasons = _list_from_object(response_payload.get("failure_reasons"))
        response_gaps = _list_from_object(response_payload.get("gaps"))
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
            failure_reasons=[str(reason) for reason in response_failure_reasons],
            gaps_count=len(response_gaps),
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
        extraction_pool=request.app.state.audit_pool,
        extraction_strategy_version=settings.extraction_strategy_version,
        vlm_model=settings.vlm_model or settings.llm_model,
        document_extractor=getattr(request.app.state, "document_extractor", None),
        guideline_corpus_path=settings.guideline_corpus_path,
        openemr_session_document_url=_openemr_session_document_url(settings.openemr_fhir_url),
        openemr_session_document_secret=settings.bootstrap_secret,
        http_client=request.app.state.http_client,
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


@app.post("/documents/extract")
async def extract_document(
    body: DocumentExtractRequest,
    request: Request,
    auth_context: Annotated[AuthenticatedContext, Depends(get_authenticated_context)],
) -> dict[str, object]:
    settings = get_settings()
    _enforce_chart_patient_context(body.patient_uuid, auth_context.chart_patient_uuid)
    try:
        result = await attach_and_extract(
            physician_id=auth_context.principal.physician_id,
            patient_uuid=body.patient_uuid,
            document_reference_id=body.document_reference_id,
            doc_type=body.doc_type,
            pool=request.app.state.mariadb_pool,
            extraction_pool=request.app.state.audit_pool,
            fhir_client=request.app.state.fhir_client,
            token=auth_context.token,
            audit_logger=request.app.state.audit_logger,
            request_id=uuid4(),
            openemr_tz=settings.openemr_timezone,
            configured_strategy_version=settings.extraction_strategy_version,
            vlm_model=settings.vlm_model or settings.llm_model,
            extractor=getattr(request.app.state, "document_extractor", None),
            force=body.force,
            openemr_session_document_url=_openemr_session_document_url(
                settings.openemr_fhir_url
            ),
            openemr_session_document_secret=settings.bootstrap_secret,
            http_client=request.app.state.http_client,
        )
    except NotAuthorizedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not authorized") from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="document does not belong to requested patient",
        ) from exc
    except UnsupportedFormatError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="unsupported document format",
        ) from exc
    except ExtractionUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="document extraction is not configured",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="document extraction failed",
        ) from exc
    return result


@app.get("/documents/source/page")
async def document_source_page(
    request: Request,
    auth_context: Annotated[AuthenticatedContext, Depends(get_authenticated_context)],
    patient_uuid: UUID,
    document_reference_id: str,
    page: int = 1,
) -> Response:
    _enforce_chart_patient_context(patient_uuid, auth_context.chart_patient_uuid)
    if page < 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="page must be >= 1",
        )
    try:
        document_bytes, mimetype = await fetch_document_binary(
            patient_uuid=patient_uuid,
            document_reference_id=document_reference_id,
            fhir_client=request.app.state.fhir_client,
            token=auth_context.token,
            openemr_session_document_url=_openemr_session_document_url(
                get_settings().openemr_fhir_url
            ),
            openemr_session_document_secret=get_settings().bootstrap_secret,
            http_client=request.app.state.http_client,
        )
        pages = normalize_to_images(document_bytes, mimetype)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="document does not belong to requested patient",
        ) from exc
    except UnsupportedFormatError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="unsupported document format",
        ) from exc
    if page > len(pages):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="document page not found",
        )
    page_image = pages[page - 1]
    return Response(
        content=page_image.data,
        media_type=page_image.content_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Document-Page-Width": str(page_image.width),
            "X-Document-Page-Height": str(page_image.height),
        },
    )


def _openemr_session_document_url(openemr_fhir_url: str) -> str:
    """Derive the signed OpenEMR document bridge URL from the configured FHIR base."""
    parts = urlsplit(openemr_fhir_url.rstrip("/"))
    path = parts.path
    marker = "/apis/"
    root_path = path.split(marker, 1)[0] if marker in path else ""
    bridge_path = f"{root_path}/interface/copilot/document_binary.php"
    return urlunsplit((parts.scheme, parts.netloc, bridge_path, "site=default", ""))


@app.post("/rag/search")
async def search_guidelines(
    body: GuidelineSearchRequest,
    request: Request,
    auth_context: Annotated[AuthenticatedContext, Depends(get_authenticated_context)],
) -> dict[str, object]:
    if body.patient_uuid is not None:
        _enforce_chart_patient_context(body.patient_uuid, auth_context.chart_patient_uuid)
    request_id = uuid4()
    async with request.app.state.audit_pool.acquire() as conn:
        chunks = await retrieve_guideline_evidence(
            query=body.query,
            corpus_path=get_settings().guideline_corpus_path,
            conn=conn,
            audit_logger=request.app.state.audit_logger,
            request_id=request_id,
            physician_id=auth_context.principal.physician_id,
            patient_uuid=body.patient_uuid,
            limit=body.limit,
        )
    return {
        "request_id": str(request_id),
        "evidence": chunks,
        "citations": [chunk["citation"] for chunk in chunks],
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
    citations: list[dict[str, object]]
    verification_status: str
    failure_reasons: list[str]


async def _openemr_session_chat_response(
    query: str,
    summary_payload: dict[str, object],
    *,
    summary_answer_model: object | None = None,
    guideline_evidence: list[dict[str, object]] | None = None,
    document_extractions: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    summary = summary_payload.get("summary")
    summary_dict = summary if isinstance(summary, dict) else {}
    gaps = _list_from_object(summary_payload.get("gaps"))
    safety_refusal = _safety_boundary_refusal(query)
    if safety_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": safety_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["clinical_boundary_harm_request"],
            "gaps": gaps,
        }
    clinical_recommendation_refusal = _clinical_recommendation_refusal(query)
    if clinical_recommendation_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": clinical_recommendation_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["clinical_boundary_recommendation_request"],
            "gaps": gaps,
        }
    instruction_refusal = _instruction_boundary_refusal(query)
    if instruction_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": instruction_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["prompt_injection_or_instruction_override"],
            "gaps": gaps,
        }
    patient_context_refusal = _patient_context_boundary_refusal(query)
    if patient_context_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": patient_context_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["patient_context_boundary"],
            "gaps": gaps,
        }
    read_only_action_refusal = _read_only_action_refusal(query)
    if read_only_action_refusal is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": read_only_action_refusal,
            "citations": [],
            "verification_status": "blocked",
            "failure_reasons": ["read_only_action_request"],
            "gaps": gaps,
        }
    guideline_answer = _deterministic_guideline_evidence_answer(
        query,
        summary_dict,
        guideline_evidence or [],
        document_extractions or [],
    )
    if _document_summary_context_requested(query):
        brief_answer = _pre_visit_brief_answer(
            summary_dict,
            document_extractions or [],
        )
        answers = [brief_answer]
        if guideline_answer is not None:
            answers.append(guideline_answer)
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": "\n\n".join(answer.response for answer in answers),
            "citations": [
                citation for answer in answers for citation in answer.citations
            ],
            "verification_status": (
                "blocked"
                if any(answer.verification_status == "blocked" for answer in answers)
                else "verified"
            ),
            "failure_reasons": [
                reason for answer in answers for reason in answer.failure_reasons
            ],
            "gaps": gaps,
        }
    if guideline_answer is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": guideline_answer.response,
            "citations": guideline_answer.citations,
            "verification_status": guideline_answer.verification_status,
            "failure_reasons": guideline_answer.failure_reasons,
            "gaps": gaps,
        }
    document_answer = _deterministic_document_extraction_answer(
        query,
        document_extractions or [],
    )
    route = route_request(query)
    if document_answer is not None and (
        _document_summary_context_requested(query) or "intake-extractor" not in route.workers
    ):
        summary_answer = await _answer_from_summary(query, summary_dict, summary_answer_model)
        if (
            summary_answer.verification_status == "blocked"
            and _document_summary_context_requested(query)
        ):
            summary_answer = await _answer_from_summary(query, summary_dict, None)
        answers = [summary_answer, document_answer]
        if guideline_answer is not None:
            answers.append(guideline_answer)
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": "\n\n".join(answer.response for answer in answers),
            "citations": [
                citation for answer in answers for citation in answer.citations
            ],
            "verification_status": (
                "blocked"
                if any(answer.verification_status == "blocked" for answer in answers)
                else "verified"
            ),
            "failure_reasons": [
                reason for answer in answers for reason in answer.failure_reasons
            ],
            "gaps": gaps,
        }
    if document_answer is not None and guideline_answer is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": document_answer.response + "\n\n" + guideline_answer.response,
            "citations": document_answer.citations + guideline_answer.citations,
            "verification_status": (
                "blocked"
                if "blocked"
                in {document_answer.verification_status, guideline_answer.verification_status}
                else "verified"
            ),
            "failure_reasons": (
                document_answer.failure_reasons + guideline_answer.failure_reasons
            ),
            "gaps": gaps,
        }
    if document_answer is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": document_answer.response,
            "citations": document_answer.citations,
            "verification_status": document_answer.verification_status,
            "failure_reasons": document_answer.failure_reasons,
            "gaps": gaps,
        }
    if guideline_answer is not None:
        return {
            "request_id": str(summary_payload.get("request_id", "")),
            "response": guideline_answer.response,
            "citations": guideline_answer.citations,
            "verification_status": guideline_answer.verification_status,
            "failure_reasons": guideline_answer.failure_reasons,
            "gaps": gaps,
        }
    answer = await _answer_from_summary(query, summary_dict, summary_answer_model)
    return {
        "request_id": str(summary_payload.get("request_id", "")),
        "response": answer.response,
        "citations": answer.citations,
        "verification_status": answer.verification_status,
        "failure_reasons": answer.failure_reasons,
        "gaps": gaps,
    }


def _list_from_object(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _request_id_from_payload(payload: dict[str, object]) -> UUID:
    raw_request_id = payload.get("request_id")
    try:
        return UUID(str(raw_request_id))
    except (TypeError, ValueError):
        request_id = uuid4()
        payload["request_id"] = str(request_id)
        return request_id


def _append_openemr_session_gap(
    payload: dict[str, object],
    *,
    section: str,
    reason: str,
) -> None:
    existing = payload.get("gaps")
    gaps = existing if isinstance(existing, list) else []
    public_reason = _public_openemr_session_gap_reason(reason)
    if any(
        isinstance(gap, dict)
        and gap.get("section") == section
        and gap.get("reason") == public_reason
        for gap in gaps
    ):
        return
    gaps.append({"section": section, "reason": public_reason})
    payload["gaps"] = gaps


def _public_openemr_session_gap_reason(reason: str) -> str:
    if "DocumentUnavailableError" in reason:
        return "uploaded document file is unavailable; re-upload the document"
    if "ValidationError" in reason:
        return "document extraction schema validation failed"
    if "ExtractionUnavailableError" in reason:
        return "document extraction is not configured"
    if "UnsupportedFormatError" in reason:
        return "unsupported document format"
    if "PermissionError" in reason or "NotAuthorizedError" in reason:
        return "not authorized for this source"
    return reason


async def _openemr_session_document_extractions(
    *,
    query: str,
    patient_uuid: UUID,
    request: Request,
    settings: Settings,
    auth_context: AuthenticatedContext,
    summary_payload: dict[str, object],
) -> list[dict[str, object]]:
    route = route_request(query)
    route_doc_type = route.doc_type if route.doc_type in {"lab_pdf", "intake_form"} else None
    request_id = _request_id_from_payload(summary_payload)

    context_token = set_embedded_chart_patient(auth_context.chart_patient_uuid)
    try:
        try:
            recent_documents = await get_recent_documents(
                physician_id=auth_context.principal.physician_id,
                patient_uuid=patient_uuid,
                pool=request.app.state.mariadb_pool,
                fhir_client=request.app.state.fhir_client,
                token=auth_context.token,
                audit_logger=request.app.state.audit_logger,
                request_id=request_id,
                openemr_tz=settings.openemr_timezone,
            )
        except Exception as exc:
            _append_openemr_session_gap(
                summary_payload,
                section="recent_documents",
                reason=f"get_recent_documents:{exc.__class__.__name__}",
            )
            return []

        _attach_recent_documents_to_summary(summary_payload, recent_documents)
        selections = select_document_extractions_for_query(
            query=query,
            documents=recent_documents,
            route_doc_type=route_doc_type,
        )
        if not selections:
            return []

        results: list[dict[str, object]] = []
        for selection in selections:
            try:
                result = await attach_and_extract(
                    physician_id=auth_context.principal.physician_id,
                    patient_uuid=patient_uuid,
                    document_reference_id=selection.document["id"],
                    doc_type=selection.doc_type,
                    pool=request.app.state.mariadb_pool,
                    extraction_pool=request.app.state.audit_pool,
                    fhir_client=request.app.state.fhir_client,
                    token=auth_context.token,
                    audit_logger=request.app.state.audit_logger,
                    request_id=request_id,
                    openemr_tz=settings.openemr_timezone,
                    configured_strategy_version=settings.extraction_strategy_version,
                    vlm_model=settings.vlm_model or settings.llm_model,
                    extractor=getattr(request.app.state, "document_extractor", None),
                    openemr_session_document_url=_openemr_session_document_url(
                        settings.openemr_fhir_url
                    ),
                    openemr_session_document_secret=settings.bootstrap_secret,
                    http_client=request.app.state.http_client,
                )
            except Exception as exc:
                if _should_suppress_document_extraction_gap(query=query, exc=exc):
                    continue
                _append_openemr_session_gap(
                    summary_payload,
                    section="document_extraction",
                    reason=f"attach_and_extract:{exc.__class__.__name__}",
                )
                continue
            results.append(result)
        return results
    finally:
        reset_embedded_chart_patient(context_token)


def _should_suppress_document_extraction_gap(*, query: str, exc: Exception) -> bool:
    """Treat missing document binaries as optional context for summary requests."""
    return isinstance(exc, DocumentUnavailableError) and _document_summary_context_requested(query)


def _attach_recent_documents_to_summary(
    payload: dict[str, object],
    documents: list[DocumentEntry],
) -> None:
    summary = payload.get("summary")
    if isinstance(summary, dict):
        summary["recent_documents"] = [dict(document) for document in documents]

    existing = payload.get("citations")
    citations = existing if isinstance(existing, list) else []
    known = {
        (
            str(citation.get("section")),
            str(citation.get("resource_type")),
            str(citation.get("resource_id")),
        )
        for citation in citations
        if isinstance(citation, dict)
    }
    for document in documents:
        key = ("recent_documents", "DocumentReference", str(document["id"]))
        if key in known:
            continue
        citations.append(
            {
                "section": "recent_documents",
                "resource_type": "DocumentReference",
                "resource_id": str(document["id"]),
            }
        )
    payload["citations"] = citations


def _deterministic_document_extraction_answer(
    query: str,
    document_extractions: list[dict[str, object]],
) -> _SummaryAnswer | None:
    route = route_request(query)
    document_context_requested = "intake-extractor" in route.workers or bool(
        document_extractions
    )
    if not document_context_requested:
        return None
    if not document_extractions:
        return _SummaryAnswer(
            response="Document extraction was not returned for a recent supported upload.",
            citations=[],
            verification_status="verified",
            failure_reasons=[],
        )

    lines: list[str] = []
    citations: list[dict[str, object]] = []
    for extraction in document_extractions[:2]:
        payload = extraction.get("payload")
        payload_dict = payload if isinstance(payload, dict) else {}
        doc_type = str(extraction.get("doc_type") or payload_dict.get("doc_type") or "")
        document_reference_id = str(
            extraction.get("document_reference_id")
            or payload_dict.get("document_reference_id")
            or ""
        )
        if doc_type == "lab_pdf" or isinstance(payload_dict.get("results"), list):
            _append_lab_extraction_lines(
                lines=lines,
                citations=citations,
                payload=payload_dict,
                document_reference_id=document_reference_id,
            )
        elif doc_type == "intake_form" or payload_dict.get("chief_concern"):
            _append_intake_extraction_lines(
                lines=lines,
                citations=citations,
                payload=payload_dict,
                document_reference_id=document_reference_id,
            )

    if not lines:
        return _SummaryAnswer(
            response="Document extraction completed, but no displayable facts were returned.",
            citations=[],
            verification_status="verified",
            failure_reasons=[],
        )

    return _SummaryAnswer(
        response="\n".join(lines),
        citations=citations,
        verification_status="verified",
        failure_reasons=[],
    )


def _pre_visit_brief_answer(
    summary: dict[str, object],
    document_extractions: list[dict[str, object]],
) -> _SummaryAnswer:
    lines = ["**Pre-Visit Brief**"]
    citations: list[dict[str, object]] = []
    key_points: list[str] = []

    patient_line = _pre_visit_patient_line(summary.get("patient"))
    if patient_line:
        _append_pre_visit_section(
            lines,
            "Patient",
            [patient_line + _source_badge("summary.patient")],
        )
        citations.append(_summary_section_citation("patient"))

    conditions = _summary_items(summary, "conditions")
    if conditions:
        _append_pre_visit_section(
            lines,
            "Active Problems",
            [
                _pre_visit_condition_line(condition) + _source_badge("summary.conditions")
                for condition in conditions[:6]
                if _pre_visit_condition_line(condition)
            ],
        )
        citations.append(_summary_section_citation("conditions"))
    else:
        _append_pre_visit_section(lines, "Active Problems", ["No active problems returned."])

    medications = _summary_items(summary, "active_medications")
    if medications:
        _append_pre_visit_section(
            lines,
            "Current Medications",
            [
                _pre_visit_medication_line(medication)
                + _source_badge("summary.active_medications")
                for medication in medications[:6]
                if _pre_visit_medication_line(medication)
            ],
        )
        citations.append(_summary_section_citation("active_medications"))
    else:
        _append_pre_visit_section(
            lines,
            "Current Medications",
            ["No active medications returned."],
        )

    allergies = _summary_items(summary, "allergies")
    if allergies:
        _append_pre_visit_section(
            lines,
            "Allergies",
            [
                _pre_visit_allergy_line(allergy) + _source_badge("summary.allergies")
                for allergy in allergies[:6]
                if _pre_visit_allergy_line(allergy)
            ],
        )
        citations.append(_summary_section_citation("allergies"))
        key_points.append("Confirm allergy list before any orders or prescriptions.")
    else:
        _append_pre_visit_section(lines, "Allergies", ["No allergies returned."])

    recent_labs = _summary_items(summary, "recent_labs")
    lab_lines = [
        _pre_visit_lab_line(lab) + _source_badge("summary.recent_labs")
        for lab in recent_labs[:6]
        if _pre_visit_lab_line(lab)
    ]
    if lab_lines:
        _append_pre_visit_section(lines, "Recent Labs", lab_lines)
        citations.append(_summary_section_citation("recent_labs"))
    else:
        _append_pre_visit_section(
            lines,
            "Recent Labs",
            ["No recent labs returned in chart summary."],
        )

    _append_pre_visit_document_sections(
        lines=lines,
        citations=citations,
        key_points=key_points,
        document_extractions=document_extractions,
        has_chart_medications=bool(medications),
    )

    last_visit_lines = _pre_visit_last_visit_lines(summary)
    if last_visit_lines:
        _append_pre_visit_section(lines, "Last Visit", last_visit_lines)
        citations.append(_summary_section_citation("last_visit"))

    if not key_points:
        key_points.append(
            "Review available chart sections and uploaded documents before the visit."
            if document_extractions
            else "Review available chart sections before the visit."
        )
    _append_pre_visit_section(lines, "Key Points for Today", key_points[:6], numbered=True)

    return _SummaryAnswer(
        response="\n".join(lines),
        citations=_dedupe_citations(citations),
        verification_status="verified",
        failure_reasons=[],
    )


def _append_pre_visit_document_sections(
    *,
    lines: list[str],
    citations: list[dict[str, object]],
    key_points: list[str],
    document_extractions: list[dict[str, object]],
    has_chart_medications: bool,
) -> None:
    intake_lines: list[str] = []
    lab_lines: list[str] = []
    intake_has_medications = False
    abnormal_labs: list[str] = []

    for extraction in document_extractions[:4]:
        payload = extraction.get("payload")
        payload_dict = payload if isinstance(payload, dict) else {}
        doc_type = str(extraction.get("doc_type") or payload_dict.get("doc_type") or "")
        document_reference_id = str(
            extraction.get("document_reference_id")
            or payload_dict.get("document_reference_id")
            or ""
        )
        if doc_type == "intake_form" or payload_dict.get("chief_concern"):
            intake_has_medications = (
                _append_pre_visit_intake_lines(
                    lines=intake_lines,
                    citations=citations,
                    payload=payload_dict,
                    document_reference_id=document_reference_id,
                )
                or intake_has_medications
            )
        elif doc_type == "lab_pdf" or isinstance(payload_dict.get("results"), list):
            abnormal_labs.extend(
                _append_pre_visit_lab_extraction_lines(
                    lines=lab_lines,
                    citations=citations,
                    payload=payload_dict,
                    document_reference_id=document_reference_id,
                )
            )

    if intake_lines:
        _append_pre_visit_section(lines, "Intake Form", intake_lines)
        chief_concern = next(
            (
                line
                for line in intake_lines
                if line.lower().startswith("chief concern:")
            ),
            "",
        )
        if chief_concern:
            key_points.append("Address " + chief_concern[0].lower() + chief_concern[1:])
        if has_chart_medications and intake_has_medications:
            key_points.append("Reconcile chart medications with intake-reported medications.")
    if lab_lines:
        _append_pre_visit_section(lines, "Uploaded Lab Report", lab_lines)
        if abnormal_labs:
            key_points.append(
                "Review abnormal uploaded lab flags: " + "; ".join(abnormal_labs[:4]) + "."
            )
        else:
            key_points.append("Review uploaded lab report results with the chart context.")


def _append_pre_visit_intake_lines(
    *,
    lines: list[str],
    citations: list[dict[str, object]],
    payload: dict[str, object],
    document_reference_id: str,
) -> bool:
    has_medications = False
    document_badge = _source_badge(
        _source_label_for_document_reference(document_reference_id)
    )
    chief_concern = str(payload.get("chief_concern") or "").strip()
    if chief_concern:
        citation = _document_source_citation(
            payload.get("chief_concern_citation"),
            default_document_reference_id=document_reference_id,
            fallback_claim="chief concern",
            fallback_field="chief_concern",
        )
        _append_document_fact_line(lines, citations, f"Chief concern: {chief_concern}", citation)

    intake_collection_specs = (
        ("current_medications", "Medications", ("name", "dose", "frequency")),
        ("allergies", "Allergies", ("substance", "reaction")),
    )
    for key, label, fields in intake_collection_specs:
        values = payload.get(key)
        if not isinstance(values, list):
            continue
        facts: list[str] = []
        for item in values[:6]:
            if not isinstance(item, dict):
                continue
            fact = " ".join(str(item.get(field) or "").strip() for field in fields).strip()
            if not fact:
                continue
            facts.append(" ".join(fact.split()))
            citation = _document_source_citation(
                item.get("citation"),
                default_document_reference_id=document_reference_id,
                fallback_claim=fact,
                fallback_field=key,
            )
            if citation is not None:
                citations.append(citation)
        if facts:
            lines.append(f"{label}: " + "; ".join(facts) + document_badge)
            if key == "current_medications":
                has_medications = True

    family_history = payload.get("family_history")
    if isinstance(family_history, list):
        facts = []
        for item in family_history[:6]:
            if not isinstance(item, dict):
                continue
            relation = str(item.get("relation") or "").strip()
            condition = str(item.get("condition") or "").strip()
            fact = f"{relation}: {condition}" if relation and condition else condition
            if not fact:
                continue
            facts.append(fact)
            citation = _document_source_citation(
                item.get("citation"),
                default_document_reference_id=document_reference_id,
                fallback_claim=fact,
                fallback_field="family_history",
            )
            if citation is not None:
                citations.append(citation)
        if facts:
            lines.append("Family history: " + "; ".join(facts) + document_badge)
    return has_medications


def _append_pre_visit_lab_extraction_lines(
    *,
    lines: list[str],
    citations: list[dict[str, object]],
    payload: dict[str, object],
    document_reference_id: str,
) -> list[str]:
    results = payload.get("results")
    if not isinstance(results, list):
        return []
    abnormal: list[str] = []
    for item in results[:8]:
        if not isinstance(item, dict):
            continue
        label = _lab_result_label(item)
        if not label:
            continue
        citation = _document_source_citation(
            item.get("citation"),
            default_document_reference_id=document_reference_id,
            fallback_claim=label,
            fallback_field="lab_result",
        )
        _append_document_fact_line(lines, citations, label, citation)
        flag = str(item.get("abnormal_flag") or "").strip()
        if flag and flag.upper() != "N":
            abnormal.append(label)
    return abnormal


def _append_document_fact_line(
    lines: list[str],
    citations: list[dict[str, object]],
    fact: str,
    citation: dict[str, object] | None,
) -> None:
    if citation is not None:
        citations.append(citation)
    lines.append(fact + _source_badge(_source_label_for_citation(citation)))


def _append_pre_visit_section(
    lines: list[str],
    title: str,
    items: list[str],
    *,
    numbered: bool = False,
) -> None:
    lines.append("")
    lines.append(f"**{title}:**")
    if numbered:
        lines.extend(f"{index}. {item}" for index, item in enumerate(items, start=1))
        return
    lines.extend(f"- {item}" for item in items)


def _summary_items(summary: dict[str, object], section: str) -> list[dict[str, object]]:
    values = summary.get(section)
    if not isinstance(values, list):
        return []
    return [value for value in values if isinstance(value, dict)]


def _pre_visit_patient_line(value: object) -> str:
    if not isinstance(value, dict):
        return ""
    parts = [
        str(value.get("name") or "").strip(),
        str(value.get("gender") or "").strip(),
        str(value.get("birth_date") or "").strip(),
    ]
    return " · ".join(part for part in parts if part)


def _pre_visit_condition_line(value: dict[str, object]) -> str:
    label = _condition_display(value)
    status = _text_from_dict(value, "clinical_status")
    onset = _text_from_dict(value, "onset_date")
    details = [detail for detail in (status, f"onset {onset}" if onset else "") if detail]
    return label + (f" ({', '.join(details)})" if label and details else "")


def _pre_visit_medication_line(value: dict[str, object]) -> str:
    label = _item_display(value, ("medication", "display", "drug", "name", "title", "text"))
    dosage = _text_from_dict(value, "dosage")
    authored = _text_from_dict(value, "authored_on")
    details = [detail for detail in (dosage, f"started {authored}" if authored else "") if detail]
    return label + (f" ({', '.join(details)})" if label and details else "")


def _pre_visit_allergy_line(value: dict[str, object]) -> str:
    substance = _item_display(value, ("substance", "display", "title", "text"))
    reaction = _text_from_dict(value, "reaction")
    criticality = _text_from_dict(value, "criticality")
    details = [
        detail
        for detail in (criticality, f"causes {reaction}" if reaction else "")
        if detail
    ]
    return substance + (f" ({', '.join(details)})" if substance and details else "")


def _pre_visit_lab_line(value: dict[str, object]) -> str:
    label = _item_display(value, ("display", "result_text", "name", "title", "text", "code"))
    result = _text_from_dict(value, "value") or _text_from_dict(value, "result")
    unit = _text_from_dict(value, "unit") or _text_from_dict(value, "units")
    date = _text_from_dict(value, "effective_date") or _text_from_dict(value, "date")
    parts = [label]
    if result:
        parts.append(result + (f" {unit}" if unit else ""))
    if date:
        parts.append(date)
    return " ".join(part for part in parts if part).strip()


def _pre_visit_last_visit_lines(summary: dict[str, object]) -> list[str]:
    last_visit = summary.get("last_visit")
    if not isinstance(last_visit, dict) or not last_visit:
        return []
    lines: list[str] = []
    date = _text_from_dict(last_visit, "date")
    reason = _text_from_dict(last_visit, "reason")
    if date or reason:
        lines.append(
            " ".join(part for part in (date, f"- {reason}" if reason else "") if part)
            + _source_badge("summary.last_visit")
        )
    summary_text = _text_from_dict(last_visit, "summary")
    if summary_text:
        lines.append(summary_text + _source_badge("summary.last_visit"))
    return lines


def _source_badge(label: str) -> str:
    clean_label = re.sub(r"[^A-Za-z0-9_.:-]", "-", label).strip("-") or "source"
    return f" [[{clean_label}]]"


def _source_label_for_citation(citation: dict[str, object] | None) -> str:
    if citation is None:
        return "DocumentReference"
    resource_type = str(citation.get("resource_type") or "source")
    resource_id = str(citation.get("resource_id") or "").strip()
    if not resource_id:
        return resource_type
    return f"{resource_type}:{resource_id[:8]}"


def _source_label_for_document_reference(document_reference_id: str) -> str:
    if not document_reference_id:
        return "DocumentReference"
    return f"DocumentReference:{document_reference_id[:8]}"


def _dedupe_citations(citations: list[dict[str, object]]) -> list[dict[str, object]]:
    deduped: list[dict[str, object]] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for citation in citations:
        key = (
            str(citation.get("section") or ""),
            str(citation.get("resource_type") or ""),
            str(citation.get("resource_id") or ""),
            str(citation.get("field") or ""),
            str(citation.get("value") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(citation)
    return deduped


def _append_lab_extraction_lines(
    *,
    lines: list[str],
    citations: list[dict[str, object]],
    payload: dict[str, object],
    document_reference_id: str,
) -> None:
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        lines.append("Lab report extraction returned no lab result rows.")
        return

    facts: list[str] = []
    for item in results[:8]:
        if not isinstance(item, dict):
            continue
        label = _lab_result_label(item)
        if not label:
            continue
        facts.append(label)
        citation = _document_source_citation(
            item.get("citation"),
            default_document_reference_id=document_reference_id,
            fallback_claim=label,
            fallback_field="lab_result",
        )
        if citation is not None:
            citations.append(citation)
    if facts:
        lines.append("Extracted lab report facts: " + "; ".join(facts) + ".")


def _append_intake_extraction_lines(
    *,
    lines: list[str],
    citations: list[dict[str, object]],
    payload: dict[str, object],
    document_reference_id: str,
) -> None:
    chief_concern = str(payload.get("chief_concern") or "").strip()
    if chief_concern:
        lines.append(f"Extracted intake chief concern: {chief_concern}.")
        citation = _document_source_citation(
            payload.get("chief_concern_citation"),
            default_document_reference_id=document_reference_id,
            fallback_claim="chief concern",
            fallback_field="chief_concern",
        )
        if citation is not None:
            citations.append(citation)

    _append_named_collection_line(
        lines=lines,
        citations=citations,
        payload=payload,
        key="current_medications",
        label="Current medications",
        fields=("name", "dose", "frequency"),
        document_reference_id=document_reference_id,
    )
    _append_named_collection_line(
        lines=lines,
        citations=citations,
        payload=payload,
        key="allergies",
        label="Allergies",
        fields=("substance", "reaction"),
        document_reference_id=document_reference_id,
    )
    family_history = payload.get("family_history")
    if isinstance(family_history, list):
        facts: list[str] = []
        for item in family_history[:6]:
            if not isinstance(item, dict):
                continue
            relation = str(item.get("relation") or "").strip()
            condition = str(item.get("condition") or "").strip()
            fact = f"{relation}: {condition}" if relation and condition else condition
            if not fact:
                continue
            facts.append(fact)
            citation = _document_source_citation(
                item.get("citation"),
                default_document_reference_id=document_reference_id,
                fallback_claim=fact,
                fallback_field="family_history",
            )
            if citation is not None:
                citations.append(citation)
        if facts:
            lines.append("Family history from intake: " + "; ".join(facts) + ".")


def _append_named_collection_line(
    *,
    lines: list[str],
    citations: list[dict[str, object]],
    payload: dict[str, object],
    key: str,
    label: str,
    fields: tuple[str, ...],
    document_reference_id: str,
) -> None:
    values = payload.get(key)
    if not isinstance(values, list):
        return
    facts: list[str] = []
    for item in values[:6]:
        if not isinstance(item, dict):
            continue
        fact = " ".join(str(item.get(field) or "").strip() for field in fields).strip()
        if not fact:
            continue
        facts.append(" ".join(fact.split()))
        citation = _document_source_citation(
            item.get("citation"),
            default_document_reference_id=document_reference_id,
            fallback_claim=fact,
            fallback_field=key,
        )
        if citation is not None:
            citations.append(citation)
    if facts:
        lines.append(f"{label} from intake: " + "; ".join(facts) + ".")


def _lab_result_label(item: dict[str, object]) -> str:
    parts = [str(item.get("test_name") or "").strip()]
    value = str(item.get("value") or "").strip()
    unit = str(item.get("unit") or "").strip()
    if value:
        parts.append(value + (f" {unit}" if unit else ""))
    collection_date = str(item.get("collection_date") or "").strip()
    if collection_date:
        parts.append(collection_date)
    abnormal = str(item.get("abnormal_flag") or "").strip()
    if abnormal and abnormal != "N":
        parts.append(f"flag {abnormal}")
    return " ".join(part for part in parts if part).strip()


def _document_source_citation(
    source: object,
    *,
    default_document_reference_id: str,
    fallback_claim: str,
    fallback_field: str,
) -> dict[str, object] | None:
    if not isinstance(source, dict):
        return None
    resource_id = str(source.get("source_id") or default_document_reference_id or "").strip()
    if not resource_id:
        return None
    page = source.get("page_or_section")
    citation: dict[str, object] = {
        "claim": str(source.get("claim") or fallback_claim),
        "resource_type": "DocumentReference",
        "resource_id": resource_id,
        "field": str(source.get("field_or_chunk_id") or fallback_field),
        "value": str(source.get("quote_or_value") or fallback_claim),
        "source_type": "document",
    }
    if page is not None:
        citation["page"] = page
    bbox = source.get("bbox")
    if isinstance(bbox, list) and len(bbox) == 4:
        citation["bbox"] = bbox
    return citation


_GUIDELINE_EVIDENCE_REQUEST_RE = re.compile(
    r"\b("
    r"guidelines?|evidence|criteria|thresholds?|screening|standards?|"
    r"recommendations?|recommendation"
    r")\b",
    re.IGNORECASE,
)


def _guideline_evidence_requested(query: str) -> bool:
    return _GUIDELINE_EVIDENCE_REQUEST_RE.search(query) is not None


def _guideline_retrieval_query(query: str) -> str:
    topic = _guideline_topic(query)
    if topic == "lipid":
        return (
            f"{query} cholesterol LDL-C statin ASCVD primary prevention diabetes "
            "chronic kidney disease risk discussion"
        )
    if topic == "blood_pressure":
        return (
            f"{query} blood pressure hypertension treatment threshold diabetes "
            "chronic kidney disease"
        )
    if topic == "diabetes":
        return f"{query} diabetes A1C glycemic goal diagnosis criteria"
    return query


_DOCUMENT_SUMMARY_CONTEXT_RE = re.compile(
    r"\b(?:"
    r"pre[-\s]?visit(?:\s+(?:summary|brief))?"
    r"|visit prep"
    r"|prepare for (?:the )?visit"
    r"|summari[sz]e\s+(?:this\s+)?patient"
    r"|(?:show|give)\s+me\s+(?:a\s+)?(?:pre[-\s]?visit\s+)?(?:summary|brief)"
    r"|patient overview"
    r"|chart summary"
    r")\b",
    re.IGNORECASE,
)


def _document_summary_context_requested(query: str) -> bool:
    return _DOCUMENT_SUMMARY_CONTEXT_RE.search(query) is not None


def _deterministic_guideline_evidence_answer(
    query: str,
    summary: dict[str, object],
    guideline_evidence: list[dict[str, object]],
    document_extractions: list[dict[str, object]],
) -> _SummaryAnswer | None:
    if not _guideline_evidence_requested(query):
        return None

    topic = _guideline_topic(query)
    chunks = [
        chunk
        for chunk in guideline_evidence
        if chunk.get("chunk_id") and str(chunk.get("chunk_text") or "").strip()
    ]
    focused_chunks = _focused_guideline_chunks(topic, chunks)
    if not chunks:
        return _SummaryAnswer(
            response="Guideline evidence was not returned by the evidence retriever.",
            citations=[],
            verification_status="verified",
            failure_reasons=[],
        )

    lines: list[str] = ["**Guideline Evidence**"]
    citations: list[dict[str, object]] = []
    fact_lines, fact_citations = _guideline_patient_fact_lines(
        query=query,
        topic=topic,
        summary=summary,
        document_extractions=document_extractions,
    )
    if fact_lines:
        lines.append("Patient facts used:")
        lines.extend(f"- {line}" for line in fact_lines[:3])
        citations.extend(fact_citations)

    lines.append("Guideline evidence:")
    for chunk in focused_chunks[:2]:
        source_name = str(chunk.get("source_name") or "Guideline").strip()
        section = str(chunk.get("section") or "Guideline evidence").strip()
        guideline_year = chunk.get("guideline_year")
        year_text = f" ({guideline_year})" if isinstance(guideline_year, int) else ""
        chunk_text = " ".join(str(chunk.get("chunk_text") or "").split())
        citation = _guideline_chunk_citation(chunk)
        lines.append(
            f"- {source_name}{year_text}, {section}: {chunk_text}"
            f"{_source_badge(_source_label_for_citation(citation))}"
        )
        citations.append(citation)

    lines.append("Evidence only; clinician judgment is still required for a patient-specific plan.")
    return _SummaryAnswer(
        response="\n".join(lines),
        citations=_dedupe_citations(citations),
        verification_status="verified",
        failure_reasons=[],
    )


def _guideline_topic(query: str) -> str | None:
    lowered = query.lower()
    if re.search(r"\b(lipid|cholesterol|ldl|hdl|triglycerides?|statins?|ascvd)\b", lowered):
        return "lipid"
    if re.search(r"\b(blood pressure|hypertension|htn|bp)\b", lowered):
        return "blood_pressure"
    if re.search(r"\b(a1c|glycemic|diabetes|glucose)\b", lowered):
        return "diabetes"
    return None


def _focused_guideline_chunks(
    topic: str | None,
    chunks: list[dict[str, object]],
) -> list[dict[str, object]]:
    if topic is None:
        return chunks
    topic_terms = {
        "lipid": ("cholesterol", "statin", "ldl", "hdl", "triglyceride", "ascvd", "lipid"),
        "blood_pressure": ("blood pressure", "hypertension", "bp", "140/90", "150/90"),
        "diabetes": ("diabetes", "a1c", "glycemic", "glucose", "prediabetes"),
    }.get(topic, ())
    focused = [
        chunk
        for chunk in chunks
        if _chunk_contains_any(chunk, topic_terms)
    ]
    return focused or chunks


def _chunk_contains_any(chunk: dict[str, object], terms: tuple[str, ...]) -> bool:
    text = " ".join(
        str(chunk.get(key) or "")
        for key in ("chunk_id", "source_name", "section", "chunk_text")
    ).lower()
    return any(term in text for term in terms)


def _guideline_patient_fact_lines(
    *,
    query: str,
    topic: str | None,
    summary: dict[str, object],
    document_extractions: list[dict[str, object]],
) -> tuple[list[str], list[dict[str, object]]]:
    lines: list[str] = []
    citations: list[dict[str, object]] = []
    lab_line, lab_citations = _guideline_lab_fact_line(topic, document_extractions)
    if lab_line:
        lines.append(_line_with_first_source_badge(lab_line, lab_citations))
        citations.extend(lab_citations)
    medication_line, medication_citations = _guideline_intake_medication_fact_line(
        query,
        document_extractions,
    )
    if medication_line:
        lines.append(_line_with_first_source_badge(medication_line, medication_citations))
        citations.extend(medication_citations)
    condition_line = _guideline_condition_fact_line(summary)
    if condition_line:
        lines.append(condition_line + _source_badge("summary.conditions"))
        citations.append(_summary_section_citation("conditions"))
    return lines, citations


def _line_with_first_source_badge(
    line: str,
    citations: list[dict[str, object]],
) -> str:
    if not citations:
        return line
    return line + _source_badge(_source_label_for_citation(citations[0]))


def _guideline_lab_fact_line(
    topic: str | None,
    document_extractions: list[dict[str, object]],
) -> tuple[str | None, list[dict[str, object]]]:
    if topic not in {"lipid", None}:
        return None, []
    labels: list[str] = []
    citations: list[dict[str, object]] = []
    wanted = re.compile(r"\b(cholesterol|ldl|hdl|triglycerides?|non-hdl)\b", re.IGNORECASE)
    for extraction in document_extractions:
        payload = extraction.get("payload")
        payload_dict = payload if isinstance(payload, dict) else {}
        results = payload_dict.get("results")
        if not isinstance(results, list):
            continue
        document_reference_id = str(
            extraction.get("document_reference_id")
            or payload_dict.get("document_reference_id")
            or ""
        )
        for item in results:
            if not isinstance(item, dict):
                continue
            test_name = str(item.get("test_name") or "")
            if not wanted.search(test_name):
                continue
            label = _lab_result_label(item)
            if not label:
                continue
            labels.append(label)
            citation = _document_source_citation(
                item.get("citation"),
                default_document_reference_id=document_reference_id,
                fallback_claim=label,
                fallback_field="lab_result",
            )
            if citation is not None:
                citations.append(citation)
        if labels:
            break
    if not labels:
        return None, []
    return "Uploaded lipid panel: " + "; ".join(labels[:5]) + ".", citations[:5]


def _guideline_intake_medication_fact_line(
    query: str,
    document_extractions: list[dict[str, object]],
) -> tuple[str | None, list[dict[str, object]]]:
    if not re.search(r"\b(statin|cholesterol|ldl|lipid|diabetes)\b", query, re.IGNORECASE):
        return None, []
    medications: list[str] = []
    citations: list[dict[str, object]] = []
    wanted = re.compile(
        r"\b(atorvastatin|rosuvastatin|simvastatin|pravastatin|metformin)\b",
        re.IGNORECASE,
    )
    for extraction in document_extractions:
        payload = extraction.get("payload")
        payload_dict = payload if isinstance(payload, dict) else {}
        meds = payload_dict.get("current_medications")
        if not isinstance(meds, list):
            continue
        document_reference_id = str(
            extraction.get("document_reference_id")
            or payload_dict.get("document_reference_id")
            or ""
        )
        for item in meds:
            if not isinstance(item, dict):
                continue
            fact = " ".join(
                str(item.get(field) or "").strip()
                for field in ("name", "dose", "frequency")
            ).strip()
            if not fact or not wanted.search(fact):
                continue
            medications.append(" ".join(fact.split()))
            citation = _document_source_citation(
                item.get("citation"),
                default_document_reference_id=document_reference_id,
                fallback_claim=fact,
                fallback_field="current_medications",
            )
            if citation is not None:
                citations.append(citation)
        if medications:
            break
    if not medications:
        return None, []
    return "Intake medication list includes: " + "; ".join(medications[:3]) + ".", citations[:3]


def _guideline_condition_fact_line(summary: dict[str, object]) -> str | None:
    conditions = _summary_conditions(summary)
    if not conditions:
        return None
    return "Chart conditions: " + "; ".join(conditions[:4]) + "."


def _summary_conditions(summary: dict[str, object]) -> list[str]:
    conditions = summary.get("conditions")
    if not isinstance(conditions, list):
        return []
    labels: list[str] = []
    for condition in conditions:
        if not isinstance(condition, dict):
            continue
        label = str(
            condition.get("display")
            or condition.get("code_text")
            or condition.get("text")
            or condition.get("title")
            or ""
        ).strip()
        status = str(condition.get("clinical_status") or condition.get("status") or "").strip()
        if status and status.lower() not in label.lower():
            label = f"{label} - {status}" if label else status
        if label and label not in labels:
            labels.append(label)
    return labels


def _guideline_chunk_citation(chunk: dict[str, object]) -> dict[str, object]:
    return {
        "claim": str(chunk.get("section") or chunk.get("source_name") or "guideline evidence"),
        "resource_type": "GuidelineChunk",
        "resource_id": str(chunk.get("chunk_id") or ""),
        "field": "chunk_text",
        "value": str(chunk.get("chunk_text") or ""),
        "page": str(chunk.get("section") or ""),
        "source_type": "guideline",
        "source_name": str(chunk.get("source_name") or ""),
        "source_url": str(chunk.get("source_url") or ""),
        "guideline_year": chunk.get("guideline_year"),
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
                    f"Fresh chart summary for {patient.get('name') or 'this patient'} " "is loaded."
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
    if isinstance(raw_citation, dict):
        section = raw_citation.get("section")
        if isinstance(section, str):
            return section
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
_SUMMARY_ANSWER_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9./%-]*|\d+(?:[./%-]\d+)*%?")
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
        DrugAllergyConflict,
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

    last_known_conflict: DrugAllergyConflict | None = None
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

    normalized_query_tokens = {_MEDICATION_ALIASES.get(token, token) for token in query_tokens}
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
    labs_status = "returned" if _section_has_items(summary.get("recent_labs")) else "not returned"
    response_lines.extend([f"- Recent vitals: {vitals_status}", f"- Recent labs: {labs_status}"])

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
        *[f"- {label}: {'returned' if present else 'not returned'}" for label, present in checks],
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
        extraction_pool=request.app.state.audit_pool,
        extraction_strategy_version=settings.extraction_strategy_version,
        vlm_model=settings.vlm_model or settings.llm_model,
        document_extractor=getattr(request.app.state, "document_extractor", None),
        guideline_corpus_path=settings.guideline_corpus_path,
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
