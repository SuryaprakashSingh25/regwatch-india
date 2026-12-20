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


def download_pdf(
    url: str,
    timeout: int = 45,
    session: requests.Session | None = None,
    max_retries: int = 3,
) -> bytes:
    """Download a PDF document, raising on HTTP/network failure."""
    client = session or _build_pdf_session(max_retries)
    headers = {"Accept": "application/pdf,application/octet-stream,*/*"}
    response = client.get(url, timeout=timeout, headers=headers)
    response.raise_for_status()
    return response.content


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
