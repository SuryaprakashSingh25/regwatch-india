"""Telegram Bot API notifier with HTML formatting."""

from __future__ import annotations

import html
import logging
import os
from typing import Any, Callable, Mapping, Optional

import requests

from .base import Notifier

logger = logging.getLogger(__name__)

MAX_TELEGRAM_MESSAGE_LENGTH = 4096

DISCLAIMER_LINES = (
    "Automated summary for informational purposes only — not legal or financial advice.",
    "Verify against the official circular.",
)
DISCLAIMER = " ".join(DISCLAIMER_LINES)

IPO_DISCLAIMER_LINES = (
    "Automated summary of public SEBI filing — not investment advice.",
    "Always verify against the official offer document.",
)


def _escape(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _truncate(value: str, max_len: int) -> str:
    if len(value) <= max_len:
        return value
    if max_len <= 1:
        return "…"[:max_len]
    return value[: max_len - 1].rstrip() + "…"


def _render(
    title: str,
    regulator: str,
    effective_date: str,
    who_is_impacted: str,
    key_changes: list[str],
    numbers_mentioned: list[str],
    pdf_url: str,
) -> str:
    badge = _escape(regulator.upper() or "REGULATOR")
    title_html = _escape(title)
    effective_html = _escape(effective_date or "Not specified")
    impacted_html = _escape(who_is_impacted or "Not specified")
    bullets_html = "\n".join(f"• {_escape(change)}" for change in key_changes[:3])

    parts = [
        f"🏛 <b>{badge}</b> — <b>{title_html}</b>",
        "",
        f"📅 <b>Effective date:</b> {effective_html}",
        f"👥 <b>Who is impacted:</b> {impacted_html}",
        "",
        "<b>Key changes:</b>",
        bullets_html,
    ]

    if numbers_mentioned:
        numbers_html = ", ".join(_escape(n) for n in numbers_mentioned)
        parts.extend(["", f"📊 <b>Numbers mentioned:</b> {numbers_html}"])

    safe_url = _escape(pdf_url)
    parts.extend(
        [
            "",
            f'🔗 <a href="{safe_url}">Official PDF</a>',
            "",
            f"<i>{_escape(DISCLAIMER_LINES[0])}</i>",
            f"<i>{_escape(DISCLAIMER_LINES[1])}</i>",
        ]
    )
    return "\n".join(parts)


def format_telegram_message(summary: Mapping[str, Any], pdf_url: str) -> str:
    """Format an alert for Telegram HTML (always <= 4096 characters)."""
    title = " ".join(str(summary.get("title") or "Untitled circular").split())
    regulator = " ".join(str(summary.get("regulator") or "").split())
    effective_date = " ".join(str(summary.get("effective_date") or "Not specified").split())
    who_is_impacted = " ".join(str(summary.get("who_is_impacted") or "Not specified").split())

    raw_changes = summary.get("key_changes") or []
    if isinstance(raw_changes, str):
        raw_changes = [raw_changes]
    key_changes = [" ".join(str(change).split()) for change in raw_changes if str(change).strip()]
    key_changes = key_changes[:3]

    raw_numbers = summary.get("numbers_mentioned") or []
    if isinstance(raw_numbers, str):
        raw_numbers = [raw_numbers]
    numbers_mentioned = [" ".join(str(n).split()) for n in raw_numbers if str(n).strip()]

    message = _render(
        title,
        regulator,
        effective_date,
        who_is_impacted,
        key_changes,
        numbers_mentioned,
        pdf_url,
    )

    # Trim mutable text fields until the message fits Telegram's hard limit.
    while len(message) > MAX_TELEGRAM_MESSAGE_LENGTH:
        candidates: list[tuple[str, int, str]] = [
            ("title", len(title), title),
            ("impacted", len(who_is_impacted), who_is_impacted),
        ]
        for index, change in enumerate(key_changes):
            candidates.append((f"bullet_{index}", len(change), change))
        if numbers_mentioned:
            numbers_joined = ", ".join(numbers_mentioned)
            candidates.append(("numbers", len(numbers_joined), numbers_joined))

        field, length, _ = max(candidates, key=lambda entry: entry[1])
        if length <= 24:
            # Fallback: hard-trim the numbers list or drop it, then bullets.
            if numbers_mentioned:
                numbers_mentioned = []
            elif key_changes:
                key_changes = key_changes[:-1]
            else:
                break
        else:
            new_len = max(24, int(length * 0.8))
            if field == "title":
                title = _truncate(title, new_len)
            elif field == "impacted":
                who_is_impacted = _truncate(who_is_impacted, new_len)
            elif field == "numbers":
                numbers_mentioned = [_truncate(", ".join(numbers_mentioned), new_len)]
            elif field.startswith("bullet_"):
                idx = int(field.split("_", 1)[1])
                key_changes[idx] = _truncate(key_changes[idx], new_len)

        message = _render(
            title,
            regulator,
            effective_date,
            who_is_impacted,
            key_changes,
            numbers_mentioned,
            pdf_url,
        )

    return message[:MAX_TELEGRAM_MESSAGE_LENGTH]


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _normalize_ipo_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [line for line in value.splitlines() if line.strip()]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = [value]
    return [_clean_text(item) for item in items if _clean_text(item)]


def _format_financial_entry(entry: Any) -> str:
    if isinstance(entry, Mapping):
        summary_text = _clean_text(entry.get("summary"))
        period = _clean_text(entry.get("period") or entry.get("year"))
        revenue = _clean_text(entry.get("revenue"))
        ebitda = _clean_text(entry.get("ebitda"))
        pat = _clean_text(entry.get("pat"))
        if summary_text and not any((period, revenue, ebitda, pat)):
            return summary_text
        metrics: list[str] = []
        if revenue:
            metrics.append(f"Revenue: {revenue}")
        if ebitda:
            metrics.append(f"EBITDA: {ebitda}")
        if pat:
            metrics.append(f"PAT: {pat}")
        body = "; ".join(metrics)
        if period and body:
            return f"{period} — {body}"
        return body or period or summary_text
    return _clean_text(entry)


def _render_ipo(
    company_name: str,
    filing_type: str,
    filing_date: str,
    issue_structure: str,
    objects: list[str],
    financials: list[str],
    risks: list[str],
    litigation: str,
    numbers: list[str],
    links: list[tuple[str, str]],
) -> str:
    badge = _escape(filing_type or "DRHP/RHP")
    parts = [
        f"🏷 <b>[IPO • {badge}]</b>",
        f"🏢 <b>{_escape(company_name)}</b>",
    ]
    if filing_date:
        parts.append(f"📅 <b>Filed:</b> {_escape(filing_date)}")

    parts.extend(
        [
            "",
            f"<b>Issue structure:</b> {_escape(issue_structure)}",
            "",
            "<b>Objects of the issue:</b>",
            "\n".join(f"• {_escape(item)}" for item in objects),
            "",
            "<b>Key financials:</b>",
            "\n".join(f"• {_escape(item)}" for item in financials),
            "",
            "<b>Top risks:</b>",
            "\n".join(f"• {_escape(item)}" for item in risks),
        ]
    )

    if litigation:
        parts.extend(["", f"<b>Litigation:</b> {_escape(litigation)}"])

    if numbers:
        numbers_html = ", ".join(_escape(n) for n in numbers)
        parts.extend(["", f"📊 <b>Numbers mentioned:</b> {numbers_html}"])

    if links:
        parts.append("")
        for label, url in links:
            parts.append(f'🔗 <a href="{_escape(url)}">{_escape(label)}</a>')

    parts.extend(
        [
            "",
            f"<i>{_escape(IPO_DISCLAIMER_LINES[0])}</i>",
            f"<i>{_escape(IPO_DISCLAIMER_LINES[1])}</i>",
        ]
    )
    return "\n".join(parts)


def format_ipo_telegram_message(summary: Mapping[str, Any], pdf_url: str) -> str:
    """Format a SEBI IPO alert for Telegram HTML (always <= 4096 chars)."""
    metadata_raw = summary.get("metadata")
    metadata: Mapping[str, Any] = metadata_raw if isinstance(metadata_raw, Mapping) else {}

    company_name = (
        _clean_text(summary.get("company_name"))
        or _clean_text(summary.get("title"))
        or "Untitled IPO filing"
    )
    filing_type = (
        _clean_text(summary.get("filing_type"))
        or _clean_text(metadata.get("document_type"))
        or "DRHP/RHP"
    )
    filing_date = _clean_text(
        summary.get("filing_date") or summary.get("date") or ""
    )
    issue_structure = _clean_text(summary.get("issue_structure")) or (
        "Not disclosed in provided text"
    )

    objects = _normalize_ipo_list(summary.get("objects_of_the_issue"))
    if not objects:
        objects = ["Not disclosed in provided text"]

    financials = [
        line
        for line in (
            _format_financial_entry(entry)
            for entry in _normalize_ipo_raw_list(summary.get("key_financials"))
        )
        if line
    ]
    if not financials:
        financials = ["Not disclosed in provided text"]

    risks = _normalize_ipo_list(summary.get("top_risks"))[:3]
    if not risks:
        risks = ["Not disclosed in provided text"]

    litigation = _clean_text(summary.get("litigation_summary"))
    numbers = _normalize_ipo_list(summary.get("numbers_mentioned"))

    full_url = _clean_text(
        summary.get("full_filing_url")
        or metadata.get("full_filing_url")
        or metadata.get("full_pdf_url")
        or ""
    )
    preferred = _clean_text(metadata.get("preferred"))
    abridged_url = _clean_text(
        summary.get("abridged_pdf_url") or metadata.get("abridged_url") or ""
    )
    if not abridged_url and preferred == "abridged":
        abridged_url = _clean_text(pdf_url)
    if not full_url and not abridged_url:
        full_url = _clean_text(pdf_url)
    elif not full_url and preferred != "abridged":
        full_url = _clean_text(pdf_url)

    links: list[tuple[str, str]] = []
    if abridged_url:
        links.append(("Abridged Prospectus (PDF)", abridged_url))
    if full_url and full_url != abridged_url:
        links.append(("Full filing (DRHP / RHP)", full_url))
    if not links and pdf_url:
        links.append(("Official filing", _clean_text(pdf_url)))

    def build() -> str:
        return _render_ipo(
            company_name,
            filing_type,
            filing_date,
            issue_structure,
            objects,
            financials,
            risks,
            litigation,
            numbers,
            links,
        )

    message = build()
    for _ in range(200):
        if len(message) <= MAX_TELEGRAM_MESSAGE_LENGTH:
            break
        candidates: list[tuple[str, int]] = [
            ("issue_structure", len(issue_structure)),
            ("litigation", len(litigation)),
        ]
        for index, item in enumerate(objects):
            candidates.append((f"objects_{index}", len(item)))
        for index, item in enumerate(financials):
            candidates.append((f"financials_{index}", len(item)))
        for index, item in enumerate(risks):
            candidates.append((f"risks_{index}", len(item)))
        if numbers:
            candidates.append(("numbers", len(", ".join(numbers))))

        field, length = max(candidates, key=lambda entry: entry[1])
        if length <= 24:
            if field == "issue_structure":
                issue_structure = _truncate(issue_structure, 24)
            elif field == "litigation":
                litigation = ""
            elif field == "numbers":
                numbers = []
            elif field.startswith("objects_"):
                objects.pop(int(field.split("_", 1)[1]))
            elif field.startswith("financials_"):
                financials.pop(int(field.split("_", 1)[1]))
            elif field.startswith("risks_"):
                risks.pop(int(field.split("_", 1)[1]))
            else:
                break
        else:
            new_len = max(24, int(length * 0.8))
            if field == "issue_structure":
                issue_structure = _truncate(issue_structure, new_len)
            elif field == "litigation":
                litigation = _truncate(litigation, new_len)
            elif field == "numbers":
                numbers = [_truncate(", ".join(numbers), new_len)]
            elif field.startswith("objects_"):
                index = int(field.split("_", 1)[1])
                objects[index] = _truncate(objects[index], new_len)
            elif field.startswith("financials_"):
                index = int(field.split("_", 1)[1])
                financials[index] = _truncate(financials[index], new_len)
            elif field.startswith("risks_"):
                index = int(field.split("_", 1)[1])
                risks[index] = _truncate(risks[index], new_len)
        message = build()

    return message[:MAX_TELEGRAM_MESSAGE_LENGTH]


def _normalize_ipo_raw_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, Mapping)):
        return [value]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


class TelegramNotifier(Notifier):
    """Send alerts via the Telegram Bot API."""

    def __init__(
        self,
        token: Optional[str] = None,
        chat_id: Optional[str] = None,
        timeout: int = 20,
        formatter: Optional[Callable[[Mapping[str, Any], str], str]] = None,
    ) -> None:
        self.token = (token if token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        self.timeout = timeout
        self.formatter = formatter or format_telegram_message

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def send_alert(self, summary: Mapping[str, Any], pdf_url: str) -> bool:
        if not self.configured:
            logger.error("Telegram notifier is missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
            return False

        message = self.formatter(summary, pdf_url)
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            response = requests.post(url, json=payload, timeout=self.timeout)
        except requests.RequestException as exc:
            logger.error("Telegram request failed: %s", type(exc).__name__)
            return False

        if response.status_code >= 400:
            # Avoid logging the request URL since it embeds the bot token.
            logger.error(
                "Telegram API returned HTTP %s: %s",
                response.status_code,
                response.text[:300],
            )
            return False
        return True
