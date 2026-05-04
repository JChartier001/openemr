"""Unit tests for FHIRClient.get_binary (W2_ARCHITECTURE.md §10).

The Binary endpoint serves raw document bytes with the original mimetype
(verified Phase 0.5: OpenEMR's BaseDocumentDownloader sets Content-Type to
the document's stored mimetype, not application/octet-stream).
"""

from __future__ import annotations

import httpx
import pytest
import respx

from app.tools.fhir_client import FHIRClient, FHIRError

BASE = "http://openemr/apis/default/fhir"
PDF_MAGIC = b"%PDF-1.7\n%random binary..."
PNG_MAGIC = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.mark.asyncio
async def test_get_binary_returns_bytes_and_content_type() -> None:
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Binary/doc-uuid-1").mock(
            return_value=httpx.Response(
                200,
                content=PDF_MAGIC,
                headers={"Content-Type": "application/pdf"},
            )
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            body, mimetype = await client.get_binary("doc-uuid-1", token="abc")

        request = route.calls.last.request
        assert request.headers["Authorization"] == "Bearer abc"
        assert request.headers["Accept"] == "*/*"
        assert body == PDF_MAGIC
        assert mimetype == "application/pdf"


@pytest.mark.asyncio
async def test_get_binary_strips_charset_from_content_type() -> None:
    """Some FHIR servers append `; charset=...` to text-based Content-Types.
    We want the bare mimetype for downstream MIME dispatch."""
    async with respx.mock(base_url=BASE) as router:
        router.get("/Binary/doc-2").mock(
            return_value=httpx.Response(
                200,
                content=b"<xml/>",
                headers={"Content-Type": "application/xml; charset=utf-8"},
            )
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            _, mimetype = await client.get_binary("doc-2", token="abc")
        assert mimetype == "application/xml"


@pytest.mark.asyncio
async def test_get_binary_image_content_type_preserved() -> None:
    """PNG/JPEG/TIFF mimetypes pass through unchanged — important because
    normalize_to_images dispatches on the returned mimetype."""
    async with respx.mock(base_url=BASE) as router:
        router.get("/Binary/img-1").mock(
            return_value=httpx.Response(
                200, content=PNG_MAGIC, headers={"Content-Type": "image/png"}
            )
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            body, mimetype = await client.get_binary("img-1", token="abc")
        assert body == PNG_MAGIC
        assert mimetype == "image/png"


@pytest.mark.asyncio
async def test_get_binary_404_raises() -> None:
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Binary/missing").mock(
            return_value=httpx.Response(404, text="not found")
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            with pytest.raises(FHIRError, match="404"):
                await client.get_binary("missing", token="abc")
        assert route.call_count == 1  # no retry on 4xx


@pytest.mark.asyncio
async def test_get_binary_5xx_retries() -> None:
    async with respx.mock(base_url=BASE) as router:
        route = router.get("/Binary/flaky").mock(
            side_effect=[
                httpx.Response(503, text="busy"),
                httpx.Response(
                    200, content=PDF_MAGIC, headers={"Content-Type": "application/pdf"}
                ),
            ]
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            body, mimetype = await client.get_binary("flaky", token="abc")
        assert body == PDF_MAGIC
        assert mimetype == "application/pdf"
        assert route.call_count == 2


@pytest.mark.asyncio
async def test_get_binary_missing_content_type_raises() -> None:
    async with respx.mock(base_url=BASE) as router:
        # respx defaults to a Content-Type, so explicitly clear it.
        router.get("/Binary/no-type").mock(
            return_value=httpx.Response(200, content=PDF_MAGIC, headers={"Content-Type": ""})
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            with pytest.raises(FHIRError, match="missing Content-Type"):
                await client.get_binary("no-type", token="abc")


@pytest.mark.asyncio
async def test_get_binary_empty_body_raises() -> None:
    async with respx.mock(base_url=BASE) as router:
        router.get("/Binary/empty").mock(
            return_value=httpx.Response(
                200, content=b"", headers={"Content-Type": "application/pdf"}
            )
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            with pytest.raises(FHIRError, match="empty"):
                await client.get_binary("empty", token="abc")


@pytest.mark.asyncio
async def test_get_binary_handles_large_payload() -> None:
    """Multi-megabyte PDFs need a higher timeout and full-bytes return."""
    big = PDF_MAGIC + (b"x" * 5_000_000)  # ~5 MB
    async with respx.mock(base_url=BASE) as router:
        router.get("/Binary/big").mock(
            return_value=httpx.Response(
                200, content=big, headers={"Content-Type": "application/pdf"}
            )
        )
        async with httpx.AsyncClient() as http:
            client = FHIRClient(BASE, http)
            body, mimetype = await client.get_binary("big", token="abc")
        assert len(body) == len(big)
        assert mimetype == "application/pdf"
