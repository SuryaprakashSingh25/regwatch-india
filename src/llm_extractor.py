"""Multi-provider LLM extraction with automatic failover.

Provider order: Groq -> Gemini -> OpenRouter. Each provider returns strict JSON.
The default ``rbi`` profile extracts RBI circular summaries (title, regulator,
effective_date, who_is_impacted, key_changes, numbers_mentioned). The
``sebi_ipo`` profile uses the IPO offer-document schema from
``src/prompts/ipo_prompt.py``.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Optional

import requests

from .adapters.base import CircularItem
from .prompts.ipo_prompt import (
    IPO_SYSTEM_PROMPT,
    build_ipo_user_prompt,
    validate_ipo_extraction,
)

logger = logging.getLogger(__name__)

MAX_PDF_TEXT_CHARS = 16000
SUPPORTED_PROFILES = ("rbi", "sebi_ipo")

SYSTEM_PROMPT = """You are a factual regulatory analyst extracting summaries of Indian regulatory circulars.

Return ONLY a single strict JSON object with exactly these keys:
{
  "title": "circular title (string)",
  "regulator": "regulator name, e.g. RBI, SEBI, FSSAI (string)",
  "effective_date": "effective/applicable date as stated in the circular, or 'Not specified' (string)",
  "who_is_impacted": "concise description of the regulated entities/people impacted (string)",
  "key_changes": ["concise factual bullet 1", "concise factual bullet 2", "concise factual bullet 3"],
  "numbers_mentioned": ["verbatim amount/percentage/date from the circular", "..."]
}

Rules:
- Use ONLY facts explicitly present in the provided circular text. Never invent or infer facts.
- "key_changes" must contain exactly 3 concise factual bullets (max ~30 words each), without leading bullet markers.
- "numbers_mentioned" must list every rupee amount, percentage, threshold, limit, timeline, and date that appears in your summary, copied VERBATIM from the circular text (exact same digits, units, and wording).
- Do NOT give legal, financial, tax, or investment advice. Do NOT use advisory or buy/sell language (no "buy", "sell", "hold", "recommend", "should invest", etc.).
- "effective_date" must be copied from the circular; use "Not specified" only when absent.
- Output valid JSON only. No markdown fences, no commentary, no extra keys."""


class LLMExtractionError(RuntimeError):
    """Raised when every configured LLM provider fails."""


# Advisory / buy-sell phrasing that must never appear in generated summaries.
_ADVICE_RE = re.compile(
    r"\b(?:"
    r"strong\s+(?:buy|sell)"
    r"|(?:buy|sell)\s+now"
    r"|we\s+recommend"
    r"|you\s+should\s+(?:buy|sell|invest|hold)"
    r"|investors?\s+should\s+(?:buy|sell|invest|hold)"
    r"|recommend(?:ed|ing)?\s+(?:buying|selling|investing|holding|to\s+buy|to\s+sell|a\s+buy|a\s+sell)"
    r")\b",
    re.IGNORECASE,
)


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def parse_json_response(content: str) -> dict[str, Any]:
    """Extract a JSON object from a model response."""
    cleaned = _strip_code_fences(content)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("Model response did not contain a JSON object")
        parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Model response JSON was not an object")
    return parsed


def _clean_string(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _clean_bullet(value: Any) -> str:
    text = _clean_string(value)
    text = re.sub(r"^\s*(?:[-*•‣▪◦]+|\d+[.)])\s*", "", text)
    return text.strip()


def validate_extraction(
    data: dict[str, Any],
    fallback_title: str = "",
    fallback_regulator: str = "",
) -> dict[str, Any]:
    """Validate and normalize an extracted payload into the strict schema."""
    if not isinstance(data, dict):
        raise ValueError("Extraction must be a JSON object")

    title = _clean_string(data.get("title")) or _clean_string(fallback_title)
    regulator = _clean_string(data.get("regulator")) or _clean_string(fallback_regulator)
    effective_date = _clean_string(data.get("effective_date")) or "Not specified"
    who_is_impacted = _clean_string(data.get("who_is_impacted"))

    raw_changes = data.get("key_changes")
    if isinstance(raw_changes, str):
        raw_changes = [line for line in raw_changes.splitlines() if line.strip()]
    if not isinstance(raw_changes, list):
        raise ValueError("key_changes must be a list")
    key_changes = [_clean_bullet(item) for item in raw_changes if _clean_bullet(item)]
    key_changes = key_changes[:3]
    if not key_changes:
        raise ValueError("key_changes must contain at least one bullet")

    raw_numbers = data.get("numbers_mentioned", [])
    if raw_numbers is None:
        raw_numbers = []
    if isinstance(raw_numbers, (str, int, float)):
        raw_numbers = [raw_numbers]
    if not isinstance(raw_numbers, list):
        raise ValueError("numbers_mentioned must be a list")
    numbers: list[str] = []
    seen: set[str] = set()
    for item in raw_numbers:
        cleaned = _clean_string(item)
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            numbers.append(cleaned)

    summary = {
        "title": title,
        "regulator": regulator,
        "effective_date": effective_date,
        "who_is_impacted": who_is_impacted,
        "key_changes": key_changes,
        "numbers_mentioned": numbers,
    }

    text_to_check = " ".join(
        [summary["title"], summary["who_is_impacted"], *summary["key_changes"]]
    )
    if _ADVICE_RE.search(text_to_check):
        raise ValueError("Generated summary contained forbidden advisory/buy-sell language")

    return summary


class LLMExtractor:
    """Failover LLM client: Groq -> Gemini -> OpenRouter."""

    def __init__(self, timeout: int = 60, profile: str = "rbi") -> None:
        if profile not in SUPPORTED_PROFILES:
            raise ValueError(
                f"Unknown extraction profile {profile!r}; expected one of {SUPPORTED_PROFILES}"
            )
        self.profile = profile
        self.system_prompt = IPO_SYSTEM_PROMPT if profile == "sebi_ipo" else SYSTEM_PROMPT
        self.timeout = timeout
        self.providers = self._build_providers()

    @staticmethod
    def _build_providers() -> list[dict[str, str]]:
        providers: list[dict[str, str]] = []

        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        if groq_key:
            providers.append(
                {
                    "name": "groq",
                    "api_key": groq_key,
                    "model": os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip(),
                }
            )

        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        if gemini_key:
            providers.append(
                {
                    "name": "gemini",
                    "api_key": gemini_key,
                    "model": os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip(),
                }
            )

        openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if openrouter_key:
            providers.append(
                {
                    "name": "openrouter",
                    "api_key": openrouter_key,
                    "model": os.getenv(
                        "OPENROUTER_MODEL", "openrouter/free"
                    ).strip(),
                }
            )

        return providers

    def extract(self, item: CircularItem, pdf_text: str) -> dict[str, Any]:
        """Extract a verified-schema summary, failing over between providers."""
        if not self.providers:
            raise LLMExtractionError(
                "No LLM API keys configured (GROQ_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY)"
            )

        if self.profile == "sebi_ipo":
            user_prompt = build_ipo_user_prompt(item, pdf_text)
        else:
            user_prompt = self._build_user_prompt(item, pdf_text)
        errors: list[str] = []

        for provider in self.providers:
            name = provider["name"]
            try:
                raw_content = self._call_provider(provider, user_prompt)
                parsed = parse_json_response(raw_content)
                if self.profile == "sebi_ipo":
                    return validate_ipo_extraction(
                        parsed,
                        fallback_company_name=item.company_name or item.title,
                        fallback_filing_type=item.filing_type or "",
                    )
                return validate_extraction(
                    parsed,
                    fallback_title=item.title,
                    fallback_regulator=item.regulator,
                )
            except Exception as exc:
                logger.warning(
                    "LLM provider %s failed (%s): %s", name, type(exc).__name__, exc
                )
                errors.append(f"{name}: {exc}")

        raise LLMExtractionError("All LLM providers failed: " + " | ".join(errors))

    @staticmethod
    def _build_user_prompt(item: CircularItem, pdf_text: str) -> str:
        truncated_text = (pdf_text or "")[:MAX_PDF_TEXT_CHARS]
        return (
            "Summarize this regulatory circular.\n\n"
            f"Regulator: {item.regulator}\n"
            f"Published date: {item.date}\n"
            f"Listing title: {item.title}\n"
            f"Detail URL: {item.detail_url or 'N/A'}\n\n"
            "CIRCULAR TEXT START\n"
            f"{truncated_text}\n"
            "CIRCULAR TEXT END\n\n"
            "Return the strict JSON object now."
        )

    def _call_provider(self, provider: dict[str, str], user_prompt: str) -> str:
        if provider["name"] == "gemini":
            return self._call_gemini(provider, user_prompt)
        if provider["name"] == "groq":
            return self._call_openai_compatible(
                provider,
                user_prompt,
                url="https://api.groq.com/openai/v1/chat/completions",
            )
        if provider["name"] == "openrouter":
            return self._call_openai_compatible(
                provider,
                user_prompt,
                url="https://openrouter.ai/api/v1/chat/completions",
                extra_headers={
                    "HTTP-Referer": "https://github.com/regwatch-india",
                    "X-Title": "regwatch-india",
                },
            )
        raise ValueError(f"Unknown provider: {provider['name']}")

    def _call_openai_compatible(
        self,
        provider: dict[str, str],
        user_prompt: str,
        url: str,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> str:
        headers = {
            "Authorization": f"Bearer {provider['api_key']}",
            "Content-Type": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        payload = {
            "model": provider["model"],
            "messages": [
                {"role": "system", "content": getattr(self, "system_prompt", SYSTEM_PROMPT)},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        }
        response = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Unexpected chat-completions response shape") from exc
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Empty model response")
        return content

    def _call_gemini(self, provider: dict[str, str], user_prompt: str) -> str:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{provider['model']}:generateContent"
        )
        payload = {
            "systemInstruction": {
                "parts": [{"text": getattr(self, "system_prompt", SYSTEM_PROMPT)}]
            },
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        response = requests.post(
            url,
            params={"key": provider["api_key"]},
            json=payload,
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
            content = "".join(part.get("text", "") for part in parts)
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Unexpected Gemini response shape") from exc
        if not content.strip():
            raise ValueError("Empty Gemini response")
        return content
