"""Base notifier interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Mapping


class Notifier(ABC):
    """Abstract alert delivery backend."""

    @abstractmethod
    def send_alert(self, summary: Mapping[str, Any], pdf_url: str) -> bool:
        """Send a formatted alert. Return True on successful delivery."""
        raise NotImplementedError
