"""WhatsApp notifier stub (Meta WhatsApp Cloud API Utility Templates).

Disabled by default via ``ENABLE_WHATSAPP=false``. This class defines the
integration seam for future delivery through Meta's WhatsApp Cloud API using
pre-approved Utility Templates; it intentionally does not send messages yet.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Mapping, Optional

from .base import Notifier

logger = logging.getLogger(__name__)


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class WhatsAppNotifier(Notifier):
    """Placeholder for future Meta WhatsApp Cloud API template alerts."""

    def __init__(
        self,
        enabled: Optional[bool] = None,
        access_token: Optional[str] = None,
        phone_number_id: Optional[str] = None,
        recipient: Optional[str] = None,
        template_name: Optional[str] = None,
        timeout: int = 20,
    ) -> None:
        self.enabled = _env_flag("ENABLE_WHATSAPP", False) if enabled is None else enabled
        self.access_token = (
            access_token
            if access_token is not None
            else os.getenv("WHATSAPP_ACCESS_TOKEN", "")
        ).strip()
        self.phone_number_id = (
            phone_number_id
            if phone_number_id is not None
            else os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
        ).strip()
        self.recipient = (
            recipient if recipient is not None else os.getenv("WHATSAPP_RECIPIENT", "")
        ).strip()
        self.template_name = (
            template_name
            if template_name is not None
            else os.getenv("WHATSAPP_TEMPLATE_NAME", "regulatory_circular_alert")
        ).strip()
        self.timeout = timeout

    def build_template_payload(self, summary: Mapping[str, Any], pdf_url: str) -> dict[str, Any]:
        """Build a future Utility Template payload without sending it.

        Planned template body parameters:
        {{1}} regulator, {{2}} title, {{3}} effective_date,
        {{4}} who_is_impacted, {{5}} key change 1, {{6}} official PDF URL.
        """
        key_changes = summary.get("key_changes") or []
        first_change = str(key_changes[0]) if key_changes else ""
        return {
            "messaging_product": "whatsapp",
            "to": self.recipient,
            "type": "template",
            "template": {
                "name": self.template_name,
                "language": {"code": os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "en")},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": str(summary.get("regulator", ""))},
                            {"type": "text", "text": str(summary.get("title", ""))},
                            {"type": "text", "text": str(summary.get("effective_date", ""))},
                            {"type": "text", "text": str(summary.get("who_is_impacted", ""))},
                            {"type": "text", "text": first_change},
                            {"type": "text", "text": pdf_url},
                        ],
                    }
                ],
            },
        }

    def send_alert(self, summary: Mapping[str, Any], pdf_url: str) -> bool:
        if not self.enabled:
            logger.info("WhatsApp notifier disabled (set ENABLE_WHATSAPP=true to enable)")
            return False
        logger.warning(
            "WhatsApp notifier is a stub and not yet implemented; skipping alert for %r",
            summary.get("title", ""),
        )
        return False
