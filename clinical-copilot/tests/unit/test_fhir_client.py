"""Unit tests for FHIRClient transport: retries on 5xx, no retries on 4xx, headers."""

from __future__ import annotations

import httpx
import pytest
import respx

from app.tools.fhir_client import FHIRClient, FHIRError

BASE = "http://openemr/apis/default/fhir"


@pytest.mark.asyncio
async def test_search_sends_bearer_and_accept_headers() -> None:
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Patient").mock(
            return_value=httpx.Response(200, json={"resourceType": "Bundle", "entry": []})
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            await client.search("Patient", {"_id": "x"}, token="abc")

        request = route.calls.last.request
        assert request.headers["Authorization"] == "Bearer abc"
        assert request.headers["Accept"] == "application/fhir+json"
        assert request.url.params["_id"] == "x"


@pytest.mark.asyncio
async def test_get_binary_returns_raw_bytes_and_content_type() -> None:
    payload = b"%PDF-1.7 synthetic"
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Binary/doc-1").mock(
            return_value=httpx.Response(
                200,
                content=payload,
                headers={"Content-Type": "application/pdf; charset=binary"},
            )
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            body, content_type = await client.get_binary("doc-1", token="abc")

        request = route.calls.last.request
        assert request.headers["Authorization"] == "Bearer abc"
        assert request.headers["Accept"] == "*/*"
    assert body == payload
    assert content_type == "application/pdf"


@pytest.mark.asyncio
async def test_4xx_does_not_retry() -> None:
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Patient/x").mock(return_value=httpx.Response(404, text="not found"))
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            with pytest.raises(FHIRError, match="404"):
                await client.read("Patient", "x", token="abc")
        assert route.call_count == 1


@pytest.mark.asyncio
async def test_5xx_retries_then_succeeds() -> None:
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Patient/x").mock(
            side_effect=[
                httpx.Response(503, text="busy"),
                httpx.Response(200, json={"resourceType": "Patient", "id": "x"}),
            ]
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            result = await client.read("Patient", "x", token="abc")
        assert result["id"] == "x"
        assert route.call_count == 2


@pytest.mark.asyncio
async def test_5xx_exhausts_retries_then_raises() -> None:
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Patient/x").mock(return_value=httpx.Response(500))
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            with pytest.raises(FHIRError, match="500"):
                await client.read("Patient", "x", token="abc")
        assert route.call_count == 3  # 1 initial + 2 retries
