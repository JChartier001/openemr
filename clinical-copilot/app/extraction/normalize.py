"""Normalize OpenEMR document bytes into page images for VLM extraction."""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class UnsupportedFormatError(ValueError):
    """Raised before any VLM call when the uploaded format is unsupported."""


@dataclass(frozen=True, slots=True)
class PageImage:
    page_number: int
    content_type: str
    data: bytes
    width: int
    height: int


DOCX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SUPPORTED_IMAGE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/tiff"})
SUPPORTED_MIME_TYPES = SUPPORTED_IMAGE_MIME_TYPES | frozenset({"application/pdf", DOCX_MIME_TYPE})


def normalize_to_images(document_bytes: bytes, mimetype: str) -> list[PageImage]:
    normalized = mimetype.split(";", 1)[0].strip().lower()
    effective = (
        normalized
        if normalized in SUPPORTED_MIME_TYPES
        else _sniff_supported_mimetype(document_bytes) or normalized
    )
    if effective == "application/pdf":
        return _pdf_to_images(document_bytes)
    if effective == DOCX_MIME_TYPE:
        return _docx_to_images(document_bytes)
    if effective in SUPPORTED_IMAGE_MIME_TYPES:
        return _image_to_images(document_bytes, effective)
    raise UnsupportedFormatError(f"unsupported document format: {normalized or 'unknown'}")


def _sniff_supported_mimetype(document_bytes: bytes) -> str | None:
    head = document_bytes[:1024].lstrip()
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if document_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if document_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if document_bytes.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    return None


def _image_to_images(document_bytes: bytes, mimetype: str) -> list[PageImage]:
    try:
        from PIL import Image, ImageSequence
    except ImportError as exc:  # pragma: no cover - exercised only in misbuilt images
        raise UnsupportedFormatError("Pillow is required for image extraction") from exc

    with Image.open(io.BytesIO(document_bytes)) as image:
        pages: list[PageImage] = []
        for index, frame in enumerate(ImageSequence.Iterator(image), start=1):
            rgb = frame.convert("RGB")
            out = io.BytesIO()
            rgb.save(out, format="PNG")
            pages.append(
                PageImage(
                    page_number=index,
                    content_type="image/png",
                    data=out.getvalue(),
                    width=rgb.width,
                    height=rgb.height,
                )
            )
        return pages


def _pdf_to_images(document_bytes: bytes) -> list[PageImage]:
    try:
        import pypdfium2
    except ImportError as exc:  # pragma: no cover - exercised only in misbuilt images
        raise UnsupportedFormatError("pypdfium2 is required for PDF extraction") from exc

    pdf = pypdfium2.PdfDocument(document_bytes)
    pages: list[PageImage] = []
    try:
        for page_index in range(len(pdf)):
            page = pdf[page_index]
            bitmap = page.render(scale=2)
            pil_image = bitmap.to_pil().convert("RGB")
            out = io.BytesIO()
            pil_image.save(out, format="PNG")
            pages.append(
                PageImage(
                    page_number=page_index + 1,
                    content_type="image/png",
                    data=out.getvalue(),
                    width=pil_image.width,
                    height=pil_image.height,
                )
            )
    finally:
        pdf.close()
    return pages


def _docx_to_images(document_bytes: bytes) -> list[PageImage]:
    converter = shutil.which("soffice") or shutil.which("libreoffice")
    if converter is None:
        raise UnsupportedFormatError("LibreOffice is required for DOCX extraction")

    with tempfile.TemporaryDirectory(prefix="copilot-docx-") as tmpdir_name:
        tmpdir = Path(tmpdir_name)
        docx_path = tmpdir / "input.docx"
        pdf_path = tmpdir / "input.pdf"
        docx_path.write_bytes(document_bytes)
        try:
            subprocess.run(  # noqa: S603 - fixed executable path, no shell, temp input path.
                [
                    converter,
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(tmpdir),
                    str(docx_path),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise UnsupportedFormatError("DOCX conversion failed") from exc
        if not pdf_path.exists():
            raise UnsupportedFormatError("DOCX conversion did not produce a PDF")
        return _pdf_to_images(pdf_path.read_bytes())
