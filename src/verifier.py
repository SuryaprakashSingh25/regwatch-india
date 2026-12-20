"""Verbatim grounding checks for numbers extracted by the LLM."""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")
_PERCENT_WORD_RE = re.compile(r"\bper\s*cent\b|\bpercent\b", re.IGNORECASE)


def _normalize_common(text: str) -> str:
    """Unicode-normalize, strip commas, and collapse whitespace."""
    normalized = unicodedata.normalize("NFKC", str(text))
    normalized = normalized.casefold()
    # Treat "per cent", "per cent.", and "percent" uniformly as "%".
    normalized = _PERCENT_WORD_RE.sub("%", normalized)
    # Commas in numbers (Indian or Western grouping) and dates are ignored.
    normalized = normalized.replace(",", "")
    normalized = _WHITESPACE_RE.sub(" ", normalized).strip()
    return normalized


def normalize_for_matching(text: str) -> str:
    """Return a comparison-friendly form of ``text``."""
    return _normalize_common(text)


def _compact(text: str) -> str:
    return _WHITESPACE_RE.sub("", _normalize_common(text))


@dataclass
class VerificationResult:
    """Outcome of grounding the extracted numbers against raw PDF text."""

    verified: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unverified


def is_verbatim(number: str, raw_pdf_text: str) -> bool:
    """Check whether ``number`` appears verbatim in ``raw_pdf_text``.

    Commas and whitespace differences (newlines, indentation, extra spaces)
    are tolerated; all other characters must match.
    """
    needle = _normalize_common(number)
    if not needle:
        return False
    haystack = _normalize_common(raw_pdf_text)
    if needle in haystack:
        return True
    needle_compact = _WHITESPACE_RE.sub("", needle)
    haystack_compact = _WHITESPACE_RE.sub("", haystack)
    return needle_compact in haystack_compact


def verify_numbers(
    numbers_mentioned: Iterable[object],
    raw_pdf_text: str,
) -> VerificationResult:
    """Split ``numbers_mentioned`` into verbatim-verified and unverified items."""
    verified: list[str] = []
    unverified: list[str] = []
    seen: set[str] = set()

    for raw_item in numbers_mentioned or []:
        if raw_item is None:
            continue
        item = " ".join(str(raw_item).split())
        if not item:
            continue
        key = _normalize_common(item)
        if key in seen:
            continue
        seen.add(key)

        if is_verbatim(item, raw_pdf_text):
            verified.append(item)
        else:
            unverified.append(item)
            logger.warning("Dropping unverified number not found in PDF: %r", item)

    return VerificationResult(verified=verified, unverified=unverified)


def apply_verification(extracted: dict, raw_pdf_text: str) -> tuple[dict, VerificationResult]:
    """Return a copy of ``extracted`` with unverified numbers dropped."""
    result = verify_numbers(extracted.get("numbers_mentioned", []), raw_pdf_text)
    cleaned = dict(extracted)
    cleaned["numbers_mentioned"] = result.verified
    return cleaned, result
