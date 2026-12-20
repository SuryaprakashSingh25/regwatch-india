"""SEBI Public Issues (IPO) adapter.

Parses the SEBI "Public Issues" filing table (the Draft Offer Documents /
Red Herring / Final Offer Documents listings, which share the same table
markup):

- Table rows: ``table#sample_1 tr`` (fallback: any table row with two ``td``)
- Date cell: first ``td`` (e.g. ``Dec 17, 2026``)
- Filing cell: second ``td``; the first anchor is the filing detail page and
  an optional sibling anchor points at an Abridged Prospectus PDF.

Priority rule (important for speed and RAM on GitHub Actions):
When a row exposes both a full DRHP/RHP filing and a Draft Abridged
Prospectus / Abridged Prospectus PDF (SEBI's standardized 12-item format under
the March 2026 ICDR amendment), the Abridged Prospectus URL is used as the
download target. The full filing URL is kept in ``metadata["full_filing_url"]``
as a clickable reference link only.

Downloads are bounded by ``MAX_PDF_MB = 15`` and ``MAX_PAGES = 20`` so a
multi-hundred page offer document cannot stall a scheduled run.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Optional
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .base import CircularItem, RegulatorAdapter

logger = logging.getLogger(__name__)

# SEBI "Public Issues" listing (Draft Offer Documents filed with SEBI).
SEBI_PUBLIC_ISSUES_URL = (
    "https://www.sebi.gov.in/sebiweb/home/HomeAction.do"
    "?doListing=yes&sid=3&ssid=15&smid=10"
)
DETAIL_URL_BASE = "https://www.sebi.gov.in/"

# Conservative download limits for huge IPO offer documents.
MAX_PDF_MB = 15
MAX_PDF_BYTES = MAX_PDF_MB * 1024 * 1024
MAX_PAGES = 20

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

FILING_DRHP = "DRHP"
FILING_UDRHP = "UDRHP"
FILING_RHP = "RHP"
FILING_ABRIDGED = "Abridged Prospectus"
FILING_DRAFT_ABRIDGED = "Draft Abridged Prospectus"
FILING_ADDENDUM = "Addendum/Corrigendum"

ALLOWED_FILING_TYPES = (
    FILING_DRHP,
    FILING_UDRHP,
    FILING_RHP,
    FILING_ABRIDGED,
    FILING_DRAFT_ABRIDGED,
    FILING_ADDENDUM,
)

_ADDENDUM_RE = re.compile(r"\b(?:addendum|corrigendum)\b", re.IGNORECASE)
_UDRHP_RE = re.compile(r"\budrhp\b", re.IGNORECASE)
_DRHP_RE = re.compile(r"\bdrhp\b", re.IGNORECASE)
_RHP_RE = re.compile(r"\brhp\b", re.IGNORECASE)
_DRAFT_ABRIDGED_RE = re.compile(r"draft\s+abridged\s+prospectus", re.IGNORECASE)
_ABRIDGED_RE = re.compile(r"abridged\s+prospectus|abridged", re.IGNORECASE)

# File-name conventions used by SEBI for Abridged Prospectus PDFs:
# ``..._AP_p.pdf``, ``..._DAP_p.pdf``, ``..._DA_p.pdf`` and variants ending
# in ``-p_p.pdf`` / ``Prospectus_p.pdf`` are covered by the anchor text too.
_ABRIDGED_FILE_RE = re.compile(
    r"(?:^|[^a-z])(?:d?ap|da)[_\-\s]?p\.pdf$",
    re.IGNORECASE,
)

# Split the company name from the first filing-type token. This intentionally
# does not split on arbitrary hyphens so names like "Coca-Cola" survive.
_FILING_TOKEN_SPLIT_RE = re.compile(
    r"\s*[-–—_:]*\s*"
    r"(?:"
    r"addendum|corrigendum"
    r"|udrhp(?:\s*[-–—]?\s*(?:i|1|ii|2))?"
    r"|drhp(?:\s*[-–—]?\s*(?:i|1|ii|2))?"
    r"|rhp(?:\s*[-–—]?\s*(?:i|1|ii|2))?"
    r"|draft\s+abridged\s+prospectus"
    r"|abridged\s+prospectus"
    r")\b",
    re.IGNORECASE,
)


def _normalize_text(value: Optional[str]) -> str:
    """Collapse internal newlines/indentation and trim."""
    if not value:
        return ""
    return " ".join(str(value).split())


def _looks_like_pdf(href: str) -> bool:
    return ".pdf" in href.lower().split("?")[0]


def is_abridged_document(text: str, href: str = "") -> bool:
    """Return True if an anchor points to an (Draft) Abridged Prospectus."""
    normalized = _normalize_text(text)

    if href:
        decoded = unquote(href.split("?")[0]).strip()
        basename = decoded.rsplit("/", 1)[-1]

        if _looks_like_pdf(href):
            if "abridged" in normalized.casefold():
                return True
            if "abridged" in basename.casefold():
                return True
            return bool(_ABRIDGED_FILE_RE.search(basename))

        # Non-PDF anchors (filing detail pages) are never the downloadable
        # abridged PDF, even when SEBI nests the PDF link inside the outer
        # anchor's visible text (live markup does this).
        return "abridged" in basename.casefold()

    return "abridged" in normalized.casefold()


def detect_filing_type(text: str, href: str = "") -> Optional[str]:
    """Detect one of the six supported filing types from text or URL."""
    normalized = _normalize_text(text)

    def _from_string(value: str) -> Optional[str]:
        if not value:
            return None
        if _ADDENDUM_RE.search(value):
            return FILING_ADDENDUM
        if _UDRHP_RE.search(value):
            return FILING_UDRHP
        if _DRHP_RE.search(value):
            return FILING_DRHP
        if _RHP_RE.search(value):
            return FILING_RHP
        if _DRAFT_ABRIDGED_RE.search(value):
            return FILING_DRAFT_ABRIDGED
        if _ABRIDGED_RE.search(value):
            return FILING_ABRIDGED
        return None

    found = _from_string(normalized)
    if found:
        return found

    if href:
        decoded = unquote(href)
        # Check filename/slug tokens; underscore separators are common.
        slug_text = re.sub(r"[_/]+", " ", decoded)
        slug_text = re.sub(r"[-]+", " ", slug_text)
        found = _from_string(slug_text)
        if found:
            return found
    return None


def extract_company_name(primary_text: str, fallback: str = "") -> str:
    """Extract the company name from a filing anchor label."""
    text = _normalize_text(primary_text)
    if text:
        split = _FILING_TOKEN_SPLIT_RE.split(text, maxsplit=1)
        candidate = split[0] if split else text
        candidate = candidate.strip(" -–—_:")
        candidate = _normalize_text(candidate)
        if candidate:
            return candidate
    return _normalize_text(fallback)


def _looks_like_detail_page(href: str) -> bool:
    return href.lower().split("?")[0].endswith((".html", ".htm"))


def parse_detail_page_pdfs(
    html: str, page_url: str = DETAIL_URL_BASE
) -> list[dict[str, str]]:
    """Extract PDF candidates from a SEBI filing detail page.

    Live SEBI detail pages embed the document in an iframe like
    ``../../../web/?file=https://www.sebi.gov.in/sebi_data/attachdocs/...pdf``.
    Older/alternate pages may expose direct ``<a href="...pdf">`` links.
    """
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(href: str, text: str = "") -> None:
        if not href or href in seen:
            return
        seen.add(href)
        candidates.append({"href": href, "text": _normalize_text(text)})

    for iframe in soup.select("iframe[src]"):
        src = (iframe.get("src") or "").strip()
        if not src:
            continue
        resolved_src = urljoin(page_url, src)
        parsed = urlparse(resolved_src)
        file_values = parse_qs(parsed.query).get("file", [])
        if file_values:
            for value in file_values:
                pdf = unquote(str(value)).strip()
                if pdf:
                    add(urljoin(page_url, pdf), iframe.get("title") or "")
        elif _looks_like_pdf(resolved_src):
            add(resolved_src, iframe.get("title") or "")

    for anchor in soup.select("a[href]"):
        href = (anchor.get("href") or "").strip()
        if not href:
            continue
        resolved = urljoin(page_url, href)
        if _looks_like_pdf(resolved):
            text = anchor.get_text(" ", strip=True) or anchor.get("title") or ""
            add(resolved, text)

    return candidates


class SEBIIPOAdapter(RegulatorAdapter):
    """Scrape Indian IPO filings from the SEBI Public Issues listing."""

    name = "SEBI"
    source = "sebi_ipo"
    max_pdf_mb = MAX_PDF_MB
    max_pdf_bytes = MAX_PDF_BYTES
    max_pages = MAX_PAGES

    def __init__(
        self,
        session: Optional[requests.Session] = None,
        url: str = SEBI_PUBLIC_ISSUES_URL,
        timeout: int = 30,
        max_retries: int = 3,
        resolve_detail_pages: bool = True,
    ) -> None:
        self.url = url
        self.timeout = timeout
        self.resolve_detail_pages = resolve_detail_pages
        self.session = session or self._build_session(max_retries)

    @staticmethod
    def _build_session(max_retries: int) -> requests.Session:
        session = requests.Session()
        retry = Retry(
            total=max_retries,
            connect=max_retries,
            read=max_retries,
            status=max_retries,
            backoff_factor=1.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset(["GET", "HEAD"]),
            raise_on_status=False,
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update(
            {
                "User-Agent": BROWSER_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-IN,en;q=0.9",
            }
        )
        return session

    def fetch(self) -> list[CircularItem]:
        """Download the SEBI Public Issues page and parse its table rows."""
        response = self.session.get(self.url, timeout=self.timeout)
        response.raise_for_status()
        items = self.parse_html(response.text)
        if self.resolve_detail_pages:
            items = [self._resolve_detail_item(item) for item in items]
        return items

    def _resolve_detail_item(self, item: CircularItem) -> CircularItem:
        """Resolve a detail-page-only row to its actual PDF URL.

        Rows without an Abridged Prospectus link (e.g. RHP / addendum rows)
        point at a SEBI detail page that embeds the PDF in an iframe. Without
        this step we would download HTML and pypdf would reject it.
        """
        metadata = dict(item.metadata or {})
        if metadata.get("preferred") != "full":
            return item
        if not item.pdf_url or _looks_like_pdf(item.pdf_url):
            return item

        detail_url = item.detail_url or item.pdf_url
        try:
            response = self.session.get(detail_url, timeout=self.timeout)
            response.raise_for_status()
        except Exception as exc:
            logger.warning("Could not resolve SEBI detail page %s: %s", detail_url, exc)
            return item

        candidates = parse_detail_page_pdfs(response.text, detail_url)
        if not candidates:
            logger.warning("No PDF link found on SEBI detail page: %s", detail_url)
            return item

        abridged = next(
            (
                candidate
                for candidate in candidates
                if is_abridged_document(candidate["text"], candidate["href"])
            ),
            None,
        )
        full = next(
            (
                candidate
                for candidate in candidates
                if not is_abridged_document(candidate["text"], candidate["href"])
            ),
            None,
        )

        metadata["detail_url"] = detail_url
        if abridged is not None:
            pdf_url = abridged["href"]
            metadata["abridged_url"] = pdf_url
            metadata["document_type"] = (
                detect_filing_type(abridged["text"], abridged["href"])
                or FILING_DRAFT_ABRIDGED
            )
            metadata["preferred"] = "abridged"
            if full is not None:
                metadata["full_filing_url"] = full["href"]
                metadata["full_pdf_url"] = full["href"]
                metadata["reference_url"] = full["href"]
            else:
                metadata.setdefault("full_filing_url", detail_url)
                metadata.setdefault("full_pdf_url", detail_url)
                metadata.setdefault("reference_url", detail_url)
        else:
            chosen = full or candidates[0]
            pdf_url = chosen["href"]
            metadata["full_filing_url"] = pdf_url
            metadata["full_pdf_url"] = pdf_url
            metadata["reference_url"] = pdf_url
            metadata["preferred"] = "full"
            metadata["document_type"] = (
                detect_filing_type(chosen["text"], chosen["href"])
                or metadata.get("document_type")
                or item.filing_type
                or FILING_RHP
            )

        logger.info("Resolved SEBI detail page to PDF for %r: %s", item.title, pdf_url)
        return replace(item, pdf_url=pdf_url, metadata=metadata)

    @staticmethod
    def parse_html(html: str, base_url: str = DETAIL_URL_BASE) -> list[CircularItem]:
        """Parse SEBI Public Issues rows from the filing table HTML."""
        soup = BeautifulSoup(html, "html.parser")
        rows = soup.select("table#sample_1 tr")
        if not rows:
            rows = soup.select("table tr")

        items: list[CircularItem] = []

        for row in rows:
            cells = row.find_all("td")
            if len(cells) < 2:
                # Header rows (``<th>`` only) and layout rows are ignored.
                continue

            date = _normalize_text(cells[0].get_text(" ", strip=True))
            title_cell = cells[1]

            anchors = [
                anchor
                for anchor in title_cell.select("a[href]")
                if (anchor.get("href") or "").strip()
            ]
            if not anchors:
                logger.debug("Skipping SEBI IPO row without any href: %s", date)
                continue

            parsed_anchors: list[dict[str, str]] = []
            for anchor in anchors:
                href = (anchor.get("href") or "").strip()
                visible_text = _normalize_text(anchor.get_text(" ", strip=True))
                if not visible_text:
                    # Fall back to the title attribute without letting it
                    # masquerade as an Abridged Prospectus marker.
                    visible_text = _normalize_text(anchor.get("title") or "")
                parsed_anchors.append(
                    {
                        "href": urljoin(base_url, href),
                        "text": visible_text,
                    }
                )

            abridged_anchors = [
                entry
                for entry in parsed_anchors
                if is_abridged_document(entry["text"], entry["href"])
            ]
            full_anchors = [
                entry
                for entry in parsed_anchors
                if not is_abridged_document(entry["text"], entry["href"])
            ]
            if not full_anchors and not abridged_anchors:
                continue

            primary = full_anchors[0] if full_anchors else abridged_anchors[0]
            primary_text = primary["text"]

            company_name = extract_company_name(primary_text)
            filing_type = detect_filing_type(primary_text, primary["href"])
            if not company_name:
                # Some rows have the company only in the row text.
                company_name = extract_company_name(
                    _normalize_text(title_cell.get_text(" ", strip=True))
                )
            if not company_name:
                company_name = "Untitled filing"
            if filing_type is None:
                filing_type = detect_filing_type(
                    _normalize_text(title_cell.get_text(" ", strip=True))
                )
            if filing_type is None:
                filing_type = FILING_DRHP if abridged_anchors else FILING_ADDENDUM

            # Prefer the first Abridged Prospectus PDF when present.
            abridged = abridged_anchors[0] if abridged_anchors else None

            detail_anchor = next(
                (entry for entry in full_anchors if _looks_like_detail_page(entry["href"])),
                None,
            )
            direct_full_pdf = next(
                (
                    entry
                    for entry in full_anchors
                    if _looks_like_pdf(entry["href"])
                    and not is_abridged_document(entry["text"], entry["href"])
                ),
                None,
            )

            detail_url: Optional[str] = None
            if detail_anchor is not None:
                detail_url = detail_anchor["href"]
            elif full_anchors:
                # Units with only a full PDF link still have a usable
                # reference click target.
                detail_url = full_anchors[0]["href"]

            full_reference_url: Optional[str] = None
            if direct_full_pdf is not None:
                full_reference_url = direct_full_pdf["href"]
            elif detail_url:
                full_reference_url = detail_url
            elif full_anchors:
                full_reference_url = full_anchors[0]["href"]

            metadata: dict[str, str] = {}
            if full_reference_url:
                metadata["full_filing_url"] = full_reference_url
                metadata["reference_url"] = full_reference_url
                if direct_full_pdf is not None:
                    metadata["full_pdf_url"] = direct_full_pdf["href"]
                else:
                    metadata["full_pdf_url"] = full_reference_url
            if detail_anchor is not None:
                metadata["detail_url"] = detail_anchor["href"]
            if abridged is not None:
                metadata["abridged_url"] = abridged["href"]
                metadata["document_type"] = (
                    detect_filing_type(abridged["text"], abridged["href"])
                    or FILING_DRAFT_ABRIDGED
                )
                metadata["preferred"] = "abridged"
                pdf_url = abridged["href"]
            else:
                metadata["document_type"] = detect_filing_type(
                    primary_text, primary["href"]
                ) or filing_type
                metadata["preferred"] = "full"
                pdf_url = (
                    direct_full_pdf["href"]
                    if direct_full_pdf is not None
                    else (detail_url or primary["href"])
                )

            if not date:
                logger.warning("Skipping SEBI IPO row without a date: %s", company_name)
                continue

            items.append(
                CircularItem(
                    regulator=SEBIIPOAdapter.name,
                    title=company_name,
                    date=date,
                    pdf_url=pdf_url,
                    detail_url=detail_url,
                    file_size=None,
                    company_name=company_name,
                    filing_type=filing_type,
                    metadata=metadata,
                )
            )

        return items


# Friendly alias matching the source slug used by the CLI.
SEBIIpoAdapter = SEBIIPOAdapter
