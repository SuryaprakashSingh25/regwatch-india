"""Lightweight PDF download and text extraction (first 10 pages max)."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Union

import requests
from pypdf import PdfReader
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

MAX_PAGES = 10
MAX_DOWNLOAD_CHUNK = 64 * 1024
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _build_pdf_session(max_retries: int = 3) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=max_retries,
        connect=max_retries,
        read=max_retries,
        status=max_retries,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
        raise_on_status=False,
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": BROWSER_USER_AGENT})
    return session


class PdfTooLargeError(RuntimeError):
    """Raised when a PDF exceeds the configured byte limit."""


class NotAPdfError(RuntimeError):
    """Raised when a download URL returns HTML instead of a PDF."""


def _looks_like_html(content_type: str, payload: bytes) -> bool:
    content_type_lower = (content_type or "").lower()
    if "text/html" in content_type_lower or "application/xhtml" in content_type_lower:
        return True
    head = (payload or b"")[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html", b"<!doc"))


def download_pdf(
    url: str,
    timeout: int = 45,
    session: requests.Session | None = None,
    max_retries: int = 3,
    max_bytes: int | None = None,
) -> bytes:
    """Download a PDF document, raising on HTTP/network failure.

    When ``max_bytes`` is provided the response is streamed and aborted as
    soon as the limit is exceeded (or Content-Length already exceeds it).
    """
    client = session or _build_pdf_session(max_retries)
    headers = {"Accept": "application/pdf,application/octet-stream,*/*"}

    if max_bytes is None:
        response = client.get(url, timeout=timeout, headers=headers)
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "")
        content = response.content
        if _looks_like_html(content_type, content):
            raise NotAPdfError(
                f"URL returned HTML ({content_type or 'no content-type'}) instead of a PDF"
            )
        return content

    response = client.get(url, timeout=timeout, headers=headers, stream=True)
    try:
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "")
        if _looks_like_html(content_type, b""):
            raise NotAPdfError(
                f"URL returned HTML ({content_type}) instead of a PDF"
            )
        content_length = response.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > max_bytes:
                    raise PdfTooLargeError(
                        f"PDF Content-Length {content_length} exceeds limit {max_bytes} bytes"
                    )
            except ValueError:
                pass

        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=MAX_DOWNLOAD_CHUNK):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise PdfTooLargeError(
                    f"PDF download exceeded limit of {max_bytes} bytes"
                )
            chunks.append(chunk)
        content = b"".join(chunks)
        if _looks_like_html(content_type, content):
            raise NotAPdfError(
                f"URL returned HTML ({content_type or 'no content-type'}) instead of a PDF"
            )
        return content
    finally:
        response.close()


def extract_text_from_bytes(pdf_bytes: bytes, max_pages: int = MAX_PAGES) -> str:
    """Extract text from PDF bytes, reading at most ``max_pages`` pages.

    Empty / scanned / encrypted PDFs gracefully return an empty string.
    """
    if not pdf_bytes:
        return ""

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:  # malformed PDF or unsupported encryption
        logger.warning("Could not open PDF: %s", exc)
        return ""

    if getattr(reader, "is_encrypted", False):
        try:
            reader.decrypt("")
        except Exception:
            logger.info("Skipping encrypted PDF that cannot be opened")
            return ""

    texts: list[str] = []
    try:
        for index, page in enumerate(reader.pages):
            if index >= max_pages:
                break
            try:
                page_text = page.extract_text() or ""
            except Exception as exc:
                logger.debug("Skipping unreadable PDF page %d: %s", index + 1, exc)
                continue
            if page_text.strip():
                texts.append(page_text)
    except Exception as exc:
        logger.warning("PDF text extraction stopped early: %s", exc)

    return "\n".join(texts).strip()


def extract_pdf_text(
    source: Union[bytes, bytearray, str, Path],
    max_pages: int = MAX_PAGES,
) -> str:
    """Extract text from PDF bytes or a local PDF path.

    Returns an empty string for empty, scanned, or unreadable PDFs.
    """
    if isinstance(source, (bytes, bytearray)):
        return extract_text_from_bytes(bytes(source), max_pages=max_pages)
    try:
        data = Path(source).read_bytes()
    except OSError as exc:
        logger.warning("Could not read local PDF %s: %s", source, exc)
        return ""
    return extract_text_from_bytes(data, max_pages=max_pages)
