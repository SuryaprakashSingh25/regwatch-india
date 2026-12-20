"""Telegram Bot API notifier with HTML formatting."""

from __future__ import annotations

import html
import logging
import os
from typing import Any, Mapping, Optional

import requests

from .base import Notifier

logger = logging.getLogger(__name__)

MAX_TELEGRAM_MESSAGE_LENGTH = 4096

DISCLAIMER_LINES = (
    "Automated summary for informational purposes only — not legal or financial advice.",
    "Verify against the official circular.",
)
DISCLAIMER = " ".join(DISCLAIMER_LINES)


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


class TelegramNotifier(Notifier):
    """Send alerts via the Telegram Bot API."""

    def __init__(
        self,
        token: Optional[str] = None,
        chat_id: Optional[str] = None,
        timeout: int = 20,
    ) -> None:
        self.token = (token if token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def send_alert(self, summary: Mapping[str, Any], pdf_url: str) -> bool:
        if not self.configured:
            logger.error("Telegram notifier is missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
            return False

        message = format_telegram_message(summary, pdf_url)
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
