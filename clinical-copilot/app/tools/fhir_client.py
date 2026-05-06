"""Async FHIR R4 client over httpx.

Per BUILD_PLAN.md §D.1: 5s per-request timeout, no retries on 4xx, exponential
backoff on 5xx (max 2 retries at 200ms then 400ms), structured error type.

The client forwards the user's bearer token; it does not authenticate the
agent itself. Authorization (panel/schedule check) is the caller's job —
this client only handles transport.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

DEFAULT_TIMEOUT_SECONDS = 5.0
RETRY_BACKOFFS_SECONDS = (0.2, 0.4)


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
        bundle = await self._request(f"/{resource_type}", token=token, params=params)
        entries = list(bundle.get("entry") or [])
        next_url = _next_link(bundle)
        while next_url:
            page = await self._request_url(next_url, token=token)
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
        return await self._request(f"/{resource_type}/{resource_id}", token=token)

    async def get_binary(self, resource_id: str, *, token: str) -> tuple[bytes, str]:
        """Fetch a FHIR Binary payload as raw bytes.

        OpenEMR's ``DocumentReference.content.attachment.url`` points to
        ``/fhir/Binary/{document_uuid}``. Unlike normal FHIR reads, this route
        returns the original document bytes and mimetype.
        """
        url = f"{self._base_url}/Binary/{resource_id}"
        return await self._request_binary_url(url, token=token)

    async def _request(
        self,
        path: str,
        *,
        token: str,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        return await self._request_url(url, token=token, params=params)

    async def _request_url(
        self,
        url: str,
        *,
        token: str,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/fhir+json",
        }
        last_exc: Exception | None = None
        for attempt in range(len(RETRY_BACKOFFS_SECONDS) + 1):
            try:
                response = await self._http.get(
                    url,
                    headers=headers,
                    params=params,
                    timeout=DEFAULT_TIMEOUT_SECONDS,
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
            return dict(response.json())
        raise FHIRError("FHIR request exhausted retries") from last_exc

    async def _request_binary_url(self, url: str, *, token: str) -> tuple[bytes, str]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "*/*",
        }
        last_exc: Exception | None = None
        for attempt in range(len(RETRY_BACKOFFS_SECONDS) + 1):
            try:
                response = await self._http.get(
                    url,
                    headers=headers,
                    timeout=DEFAULT_TIMEOUT_SECONDS,
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < len(RETRY_BACKOFFS_SECONDS):
                    await asyncio.sleep(RETRY_BACKOFFS_SECONDS[attempt])
                    continue
                raise FHIRError(f"FHIR binary request failed: {exc}") from exc
            if 500 <= response.status_code < 600:
                last_exc = FHIRError(f"FHIR HTTP {response.status_code}")
                if attempt < len(RETRY_BACKOFFS_SECONDS):
                    await asyncio.sleep(RETRY_BACKOFFS_SECONDS[attempt])
                    continue
                raise last_exc
            if response.status_code >= 400:
                raise FHIRError(f"FHIR HTTP {response.status_code}: {response.text[:200]}")
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            return response.content, content_type.split(";", 1)[0].strip().lower()
        raise FHIRError("FHIR binary request exhausted retries") from last_exc


def _next_link(bundle: dict[str, Any]) -> str | None:
    for link in bundle.get("link") or []:
        if link.get("relation") == "next" and link.get("url"):
            return str(link["url"])
    return None
