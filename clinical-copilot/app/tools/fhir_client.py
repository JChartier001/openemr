"""Async FHIR R4 client over httpx.

Per BUILD_PLAN.md §D.1: 5s per-request timeout, no retries on 4xx, exponential
backoff on 5xx (max 2 retries at 200ms then 400ms), structured error type.

The client forwards the user's bearer token; it does not authenticate the
agent itself. Authorization (panel/schedule check) is the caller's job —
this client only handles transport.

Two response paths:
- Resource JSON via ``search`` / ``read`` — Accept: application/fhir+json,
  parsed into a dict. ``search`` follows the bundle's ``next`` link until
  the server stops paginating, so callers always see a fully merged bundle.
- Raw binary via ``get_binary`` (Week 2, W2_ARCHITECTURE.md §10) — Accept: */*,
  returns (bytes, content_type). Used by intake-extractor to fetch document
  bytes for VLM extraction.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

DEFAULT_TIMEOUT_SECONDS = 5.0
RETRY_BACKOFFS_SECONDS = (0.2, 0.4)
# Binary fetches can be larger than JSON resources; raise the timeout for
# multi-megabyte PDFs without affecting the JSON path.
BINARY_TIMEOUT_SECONDS = 30.0
ACCEPT_FHIR_JSON = "application/fhir+json"
ACCEPT_ANY = "*/*"


class FHIRError(Exception):
    """FHIR transport or non-2xx response."""


class FHIRClient:
    def __init__(self, base_url: str, http_client: httpx.AsyncClient) -> None:
        self._base_url = base_url.rstrip("/")
        self._http = http_client

    async def search(
        self,
        resource_type: str,
        params: dict[str, str],
        *,
        token: str,
    ) -> dict[str, Any]:
        response = await self._send(
            f"/{resource_type}", token=token, params=params, accept=ACCEPT_FHIR_JSON
        )
        bundle = dict(response.json())
        entries = list(bundle.get("entry") or [])
        next_url = _next_link(bundle)
        while next_url:
            page_response = await self._send(
                next_url, token=token, accept=ACCEPT_FHIR_JSON
            )
            page = dict(page_response.json())
            entries.extend(page.get("entry") or [])
            next_url = _next_link(page)
        if entries:
            bundle["entry"] = entries
        return bundle

    async def read(
        self,
        resource_type: str,
        resource_id: str,
        *,
        token: str,
    ) -> dict[str, Any]:
        response = await self._send(
            f"/{resource_type}/{resource_id}", token=token, accept=ACCEPT_FHIR_JSON
        )
        return dict(response.json())

    async def get_binary(
        self,
        binary_id: str,
        *,
        token: str,
    ) -> tuple[bytes, str]:
        """Fetch raw bytes for a FHIR Binary resource.

        Returns ``(bytes, content_type)``. The ``content_type`` is taken
        verbatim from the response Content-Type header — OpenEMR's
        ``BaseDocumentDownloader`` preserves the original document mimetype
        (e.g. ``application/pdf``, ``image/png``), not
        ``application/octet-stream`` (verified Phase 0.5).

        Raises ``FHIRError`` on non-2xx, transport failure, or empty body.
        """
        response = await self._send(
            f"/Binary/{binary_id}",
            token=token,
            accept=ACCEPT_ANY,
            timeout=BINARY_TIMEOUT_SECONDS,
        )
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip()
        if not content_type:
            raise FHIRError("Binary response missing Content-Type header")
        body = response.content
        if not body:
            raise FHIRError("Binary response body is empty")
        return body, content_type

    async def _send(
        self,
        path_or_url: str,
        *,
        token: str,
        accept: str,
        params: dict[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,  # noqa: ASYNC109 — passed to httpx, not asyncio
    ) -> httpx.Response:
        """Transport with retry/error handling. Returns the raw response.

        Accepts either a path relative to ``base_url`` or a fully-qualified
        URL (FHIR pagination ``next`` links are absolute). Callers extract
        the body in whatever shape they need (JSON dict, bytes, etc.).
        Status-code handling and retry policy are unified here.
        """
        url = (
            path_or_url
            if path_or_url.startswith(("http://", "https://"))
            else f"{self._base_url}{path_or_url}"
        )
        headers = {"Authorization": f"Bearer {token}", "Accept": accept}
        last_exc: Exception | None = None
        for attempt in range(len(RETRY_BACKOFFS_SECONDS) + 1):
            try:
                response = await self._http.get(
                    url, headers=headers, params=params, timeout=timeout
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < len(RETRY_BACKOFFS_SECONDS):
                    await asyncio.sleep(RETRY_BACKOFFS_SECONDS[attempt])
                    continue
                raise FHIRError(f"FHIR request failed: {exc}") from exc
            if 500 <= response.status_code < 600:
                last_exc = FHIRError(f"FHIR HTTP {response.status_code}")
                if attempt < len(RETRY_BACKOFFS_SECONDS):
                    await asyncio.sleep(RETRY_BACKOFFS_SECONDS[attempt])
                    continue
                raise last_exc
            if response.status_code >= 400:
                raise FHIRError(f"FHIR HTTP {response.status_code}: {response.text[:200]}")
            return response
        raise FHIRError("FHIR request exhausted retries") from last_exc


def _next_link(bundle: dict[str, Any]) -> str | None:
    for link in bundle.get("link") or []:
        if link.get("relation") == "next" and link.get("url"):
            return str(link["url"])
    return None
