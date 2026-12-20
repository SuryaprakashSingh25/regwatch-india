"""RBI notifications/circulars adapter.

Parses the RBI Notifications page
(https://www.rbi.org.in/Scripts/NotificationUser.aspx).

Verified page structure:
- Container rows: ``table.tablebg tr`` (live pages omit ``<tbody>``)
- Stateful date header rows: ``td.tableheader`` (contains ``<b>`` live,
  ``h2.dop_header`` in the fixture)
- Circular title/detail link: ``a.link2``
- Direct PDF link: ``a[id^="APDF_"][href]``
- Optional file size: ``span[id^="SPDF_"]``
"""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .base import CircularItem, RegulatorAdapter

logger = logging.getLogger(__name__)

NOTIFICATIONS_URL = "https://www.rbi.org.in/Scripts/NotificationUser.aspx"
DETAIL_URL_BASE = "https://www.rbi.org.in/Scripts/"

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _normalize_text(value: Optional[str]) -> str:
    """Collapse internal newlines/indentation and trim."""
    if not value:
        return ""
    return " ".join(value.split())


class RBIAdapter(RegulatorAdapter):
    """Scrape circular notifications from the RBI website."""

    name = "RBI"

    def __init__(
        self,
        session: Optional[requests.Session] = None,
        url: str = NOTIFICATIONS_URL,
        timeout: int = 30,
        max_retries: int = 3,
    ) -> None:
        self.url = url
        self.timeout = timeout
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
        """Download the RBI notifications page and parse its circular rows."""
        response = self.session.get(self.url, timeout=self.timeout)
        response.raise_for_status()
        return self.parse_html(response.text)

    @staticmethod
    def parse_html(html: str) -> list[CircularItem]:
        """Parse circular items from the RBI notifications HTML."""
        soup = BeautifulSoup(html, "html.parser")
        items: list[CircularItem] = []
        current_date: Optional[str] = None

        # Select rows without requiring <tbody>: the live RBI page has no
        # explicit <tbody>, while the saved fixture does. Both are matched by
        # the descendant selector "table.tablebg tr".
        for row in soup.select("table.tablebg tr"):
            # Date header rows are stateful: the date applies to all following
            # circular rows until the next header row. Live pages use
            # <td class="tableheader"><b>...</b></td>; fixtures/older markup
            # nest <h2 class="dop_header"> inside the same cell.
            date_header = row.select_one("td.tableheader")
            if date_header is not None:
                parsed_date = _normalize_text(date_header.get_text(" ", strip=True))
                if parsed_date:
                    current_date = parsed_date
                continue

            title_link = row.select_one("a.link2")
            if title_link is None:
                continue

            title = _normalize_text(title_link.get_text(" ", strip=True))
            if not title:
                continue

            pdf_link = row.select_one('a[id^="APDF_"][href]')
            if pdf_link is None:
                logger.debug("Skipping RBI row without PDF link: %s", title)
                continue

            pdf_href = (pdf_link.get("href") or "").strip()
            if not pdf_href:
                logger.debug("Skipping RBI row with empty PDF href: %s", title)
                continue

            if not current_date:
                logger.warning("Skipping RBI row with no preceding date header: %s", title)
                continue

            detail_href = (title_link.get("href") or "").strip()
            detail_url = urljoin(DETAIL_URL_BASE, detail_href) if detail_href else None
            pdf_url = urljoin(DETAIL_URL_BASE, pdf_href)

            size_el = row.select_one('span[id^="SPDF_"]')
            file_size = _normalize_text(size_el.get_text(" ", strip=True)) if size_el else ""
            file_size_value = file_size or None

            items.append(
                CircularItem(
                    regulator=RBIAdapter.name,
                    title=title,
                    date=current_date,
                    pdf_url=pdf_url,
                    detail_url=detail_url,
                    file_size=file_size_value,
                )
            )

        return items
