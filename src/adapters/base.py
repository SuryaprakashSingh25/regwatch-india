"""Base interfaces shared by all regulator adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CircularItem:
    """A single regulatory circular or filing discovered by an adapter."""

    regulator: str
    title: str
    date: str
    pdf_url: str
    detail_url: Optional[str] = None
    file_size: Optional[str] = None
    # Optional structured fields used by filing-oriented adapters (e.g. SEBI IPO).
    company_name: Optional[str] = None
    filing_type: Optional[str] = None
    metadata: Optional[dict[str, str]] = None


class RegulatorAdapter(ABC):
    """Abstract base class for regulator circular sources."""

    name: str = ""

    @abstractmethod
    def fetch(self) -> list[CircularItem]:
        """Fetch and return the latest circulars from the regulator."""
        raise NotImplementedError
