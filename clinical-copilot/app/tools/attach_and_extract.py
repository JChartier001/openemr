"""Week 2 document attachment + extraction tool."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, TypedDict
from uuid import UUID

import aiomysql
import asyncpg
import httpx
from pydantic import BaseModel

from app.audit.logger import AuditLogger
from app.audit.models import AuditEvent, EventType
from app.auth.authorize import is_authorized_by_uuid
from app.auth.bootstrap import OPENEMR_SESSION_TOKEN
from app.auth.errors import NotAuthorizedError
from app.extraction.cache import (
    ensure_extractions_table,
    find_current_extraction,
    replace_current_extraction,
)
from app.extraction.normalize import UnsupportedFormatError, normalize_to_images
from app.extraction.pdf_text_bboxes import refine_pdf_citation_bboxes
from app.extraction.strategy import DocType, strategy_version
from app.extraction.vlm_extractor import ExtractionUnavailableError, UnconfiguredVisionExtractor
from app.tools.fhir_client import FHIRClient

from ._audit_helpers import Stopwatch


class _ConfidenceStats(TypedDict):
    confidence_min: float | None
    confidence_avg: float | None
    field_count: int


class DocumentUnavailableError(RuntimeError):
    """Document metadata exists, but OpenEMR could not return file bytes."""


async def attach_and_extract(
    *,
    physician_id: int,
    patient_uuid: UUID,
    document_reference_id: str,
    doc_type: DocType,
    pool: aiomysql.Pool,
    extraction_pool: asyncpg.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
    configured_strategy_version: str,
    vlm_model: str | None = None,
    extractor: Any | None = None,
    force: bool = False,
    openemr_session_document_url: str | None = None,
    openemr_session_document_secret: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    if not await is_authorized_by_uuid(
        physician_id, patient_uuid, pool=pool, openemr_tz=openemr_tz
    ):
        await _audit(
            audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            event_type=EventType.EXTRACTION_FAILED,
            document_reference_id=document_reference_id,
            doc_type=doc_type,
            failure_reason="not_authorized",
        )
        raise NotAuthorizedError(
            f"physician {physician_id} not authorized for patient {patient_uuid}"
        )

    timer = Stopwatch()
    strategy = strategy_version(configured=configured_strategy_version, model=vlm_model)
    document_bytes, mimetype = await fetch_document_binary(
        patient_uuid=patient_uuid,
        document_reference_id=document_reference_id,
        fhir_client=fhir_client,
        token=token,
        openemr_session_document_url=openemr_session_document_url,
        openemr_session_document_secret=openemr_session_document_secret,
        http_client=http_client,
    )

    try:
        pages = normalize_to_images(document_bytes, mimetype)
    except UnsupportedFormatError:
        await _audit(
            audit_logger,
            request_id=request_id,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            event_type=EventType.UNSUPPORTED_FORMAT,
            document_reference_id=document_reference_id,
            doc_type=doc_type,
            failure_reason=mimetype,
            latency_ms=timer.elapsed_ms(),
        )
        raise

    async with extraction_pool.acquire() as conn:
        await ensure_extractions_table(conn=conn)
        cached = await find_current_extraction(
            conn=conn, document_reference_id=document_reference_id
        )
        if cached is not None and cached.strategy_version == strategy and not force:
            payload = _refine_payload_bboxes(
                payload=cached.payload,
                document_bytes=document_bytes,
                mimetype=mimetype,
            )
            if payload != cached.payload:
                stats = _confidence_stats(payload)
                cached = await replace_current_extraction(
                    conn=conn,
                    document_reference_id=document_reference_id,
                    doc_type=cached.doc_type,
                    strategy_version=cached.strategy_version,
                    payload=payload,
                    confidence_min=stats["confidence_min"],
                    confidence_avg=stats["confidence_avg"],
                    field_count=stats["field_count"],
                )
            return {
                "cached": True,
                "extraction_id": str(cached.id),
                "document_reference_id": cached.document_reference_id,
                "doc_type": cached.doc_type,
                "strategy_version": cached.strategy_version,
                "payload": cached.payload,
            }

        extraction_runner = extractor or UnconfiguredVisionExtractor()
        try:
            extracted = await extraction_runner.extract(
                patient_id=str(patient_uuid),
                document_reference_id=document_reference_id,
                doc_type=doc_type,
                pages=pages,
            )
        except ExtractionUnavailableError:
            await _audit(
                audit_logger,
                request_id=request_id,
                physician_id=physician_id,
                patient_uuid=patient_uuid,
                event_type=EventType.EXTRACTION_FAILED,
                document_reference_id=document_reference_id,
                doc_type=doc_type,
                failure_reason="vlm_unavailable",
                latency_ms=timer.elapsed_ms(),
            )
            raise

        payload = _payload_from_model(extracted)
        payload = _refine_payload_bboxes(
            payload=payload,
            document_bytes=document_bytes,
            mimetype=mimetype,
        )
        stats = _confidence_stats(payload)
        record = await replace_current_extraction(
            conn=conn,
            document_reference_id=document_reference_id,
            doc_type=doc_type,
            strategy_version=strategy,
            payload=payload,
            confidence_min=stats["confidence_min"],
            confidence_avg=stats["confidence_avg"],
            field_count=stats["field_count"],
        )

    await _audit(
        audit_logger,
        request_id=request_id,
        physician_id=physician_id,
        patient_uuid=patient_uuid,
        event_type=(
            EventType.EXTRACTION_REPLACED if cached is not None else EventType.EXTRACTION_CREATED
        ),
        document_reference_id=document_reference_id,
        doc_type=doc_type,
        resource_count=stats["field_count"],
        latency_ms=timer.elapsed_ms(),
    )
    return {
        "cached": False,
        "extraction_id": str(record.id),
        "document_reference_id": record.document_reference_id,
        "doc_type": record.doc_type,
        "strategy_version": record.strategy_version,
        "payload": record.payload,
    }


async def fetch_document_binary(
    *,
    patient_uuid: UUID,
    document_reference_id: str,
    fhir_client: FHIRClient,
    token: str,
    openemr_session_document_url: str | None = None,
    openemr_session_document_secret: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[bytes, str]:
    if (
        token == OPENEMR_SESSION_TOKEN
        and openemr_session_document_url is not None
        and openemr_session_document_secret is not None
        and http_client is not None
    ):
        return await _fetch_openemr_session_document_binary(
            patient_uuid=patient_uuid,
            document_reference_id=document_reference_id,
            url=openemr_session_document_url,
            secret=openemr_session_document_secret,
            http_client=http_client,
        )

    document_reference = await fhir_client.read(
        "DocumentReference", document_reference_id, token=token
    )
    _assert_document_matches_patient(document_reference, patient_uuid)
    binary_id = _binary_id_from_document_reference(document_reference) or document_reference_id
    return await fhir_client.get_binary(binary_id, token=token)


async def _fetch_openemr_session_document_binary(
    *,
    patient_uuid: UUID,
    document_reference_id: str,
    url: str,
    secret: str,
    http_client: httpx.AsyncClient,
) -> tuple[bytes, str]:
    assertion = _signed_openemr_session_document_assertion(
        patient_uuid=patient_uuid,
        document_reference_id=document_reference_id,
        secret=secret,
    )
    response = await http_client.post(url, json={"assertion": assertion}, timeout=10.0)
    if response.status_code == 403:
        raise PermissionError("document does not belong to requested patient")
    if response.status_code == 422:
        raise DocumentUnavailableError("OpenEMR document file is unavailable")
    if response.status_code >= 400:
        raise RuntimeError("OpenEMR session document fetch failed")
    mimetype = response.headers.get("content-type", "application/octet-stream").split(";", 1)[0]
    return response.content, mimetype


def _signed_openemr_session_document_assertion(
    *,
    patient_uuid: UUID,
    document_reference_id: str,
    secret: str,
) -> str:
    payload = {
        "patient_uuid": str(patient_uuid),
        "document_reference_id": document_reference_id,
        "exp": int(time.time()) + 300,
        "nonce": secrets.token_hex(16),
    }
    payload_part = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    signature = hmac.new(secret.encode(), payload_part.encode(), hashlib.sha256).digest()
    return f"{payload_part}.{_b64url(signature)}"


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _payload_from_model(extracted: BaseModel | dict[str, Any]) -> dict[str, Any]:
    if isinstance(extracted, BaseModel):
        return extracted.model_dump(mode="json")
    return dict(extracted)


def _refine_payload_bboxes(
    *,
    payload: dict[str, Any],
    document_bytes: bytes,
    mimetype: str,
) -> dict[str, Any]:
    if mimetype.split(";", 1)[0].strip().lower() != "application/pdf":
        return payload
    return refine_pdf_citation_bboxes(document_bytes, payload)


def _assert_document_matches_patient(
    document_reference: dict[str, Any],
    patient_uuid: UUID,
) -> None:
    subject = document_reference.get("subject") or {}
    reference = str(subject.get("reference") or "")
    expected = str(patient_uuid)
    if reference.endswith(f"Patient/{expected}") or reference == f"Patient/{expected}":
        return
    if reference.endswith(expected):
        return
    raise PermissionError("DocumentReference.subject does not match patient")


def _binary_id_from_document_reference(document_reference: dict[str, Any]) -> str | None:
    for content in document_reference.get("content") or []:
        attachment = content.get("attachment") if isinstance(content, dict) else None
        if not isinstance(attachment, dict):
            continue
        url = str(attachment.get("url") or "")
        marker = "/Binary/"
        if marker in url:
            return url.rsplit(marker, 1)[-1].strip("/")
        if url.startswith("Binary/"):
            return url.split("/", 1)[1].strip("/")
    return None


def _confidence_stats(payload: dict[str, Any]) -> _ConfidenceStats:
    confidences: list[float] = []
    if isinstance(payload.get("results"), list):
        for item in payload["results"]:
            if isinstance(item, dict) and isinstance(item.get("confidence"), int | float):
                confidences.append(float(item["confidence"]))
    field_count = len(payload.get("results") or [])
    if payload.get("chief_concern"):
        field_count += 1
    for key in ("current_medications", "allergies", "family_history"):
        value = payload.get(key)
        if isinstance(value, list):
            field_count += len(value)
    return {
        "confidence_min": min(confidences) if confidences else None,
        "confidence_avg": sum(confidences) / len(confidences) if confidences else None,
        "field_count": field_count,
    }


async def _audit(
    audit_logger: AuditLogger,
    *,
    request_id: UUID,
    physician_id: int,
    patient_uuid: UUID,
    event_type: EventType,
    document_reference_id: str,
    doc_type: str,
    resource_count: int | None = None,
    failure_reason: str | None = None,
    latency_ms: int | None = None,
) -> None:
    await audit_logger.log(
        AuditEvent(
            request_id=request_id,
            event_type=event_type,
            physician_id=physician_id,
            patient_uuid=patient_uuid,
            tool_name="attach_and_extract",
            fhir_resource_type=f"DocumentReference:{doc_type}",
            fhir_resource_ids=(document_reference_id,),
            resource_count=resource_count,
            failure_reason=failure_reason,
            latency_ms=latency_ms,
        )
    )
