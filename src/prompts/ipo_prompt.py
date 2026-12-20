"""Prompt and validation for SEBI IPO filing extraction."""

from __future__ import annotations

import re
from typing import Any

MAX_IPO_PDF_TEXT_CHARS = 16000

ALLOWED_FILING_TYPES = (
    "DRHP",
    "UDRHP",
    "RHP",
    "Abridged Prospectus",
    "Draft Abridged Prospectus",
    "Addendum/Corrigendum",
)

IPO_SYSTEM_PROMPT = """You are a factual analyst extracting summaries of Indian IPO offer documents filed with SEBI.

Return ONLY a single strict JSON object with exactly these keys:
{
  "company_name": "issuer company name as stated in the filing (string)",
  "filing_type": "exactly one of: DRHP, UDRHP, RHP, Abridged Prospectus, Draft Abridged Prospectus, Addendum/Corrigendum",
  "issue_structure": "Fresh Issue vs Offer For Sale (OFS) split if disclosed, with amounts; otherwise 'Not disclosed in provided text' (string)",
  "objects_of_the_issue": ["concise factual bullet 1", "concise factual bullet 2"],
  "key_financials": [
    {
      "period": "FY2025 or stub period label as stated",
      "revenue": "revenue figure verbatim from the filing",
      "ebitda": "EBITDA figure verbatim from the filing, or 'Not disclosed'",
      "pat": "PAT / profit after tax figure verbatim from the filing"
    }
  ],
  "top_risks": ["concrete internal risk 1", "concrete internal risk 2", "concrete internal risk 3"],
  "litigation_summary": "concise factual summary of disclosed litigation or 'None disclosed in provided text' (string)",
  "numbers_mentioned": ["verbatim rupee amount/percentage/year from the filing", "..."]
}

Rules:
- Use ONLY facts explicitly present in the provided offer document text. Never invent, estimate, or infer numbers.
- "filing_type" must be exactly one of the six allowed labels above.
- "key_financials" must contain the latest 3 fiscal years and the stub period if disclosed, with revenue, EBITDA, and PAT. Omit a period only if no financials are present in the provided text; use "Not disclosed" for a missing line item.
- "objects_of_the_issue" and "top_risks" must be concise factual bullets (max ~30 words each), without leading bullet markers. "top_risks" must list 2-3 concrete company-specific/internal risks disclosed in the document.
- "numbers_mentioned" must list every rupee amount, percentage, and year that appears in your summary, copied VERBATIM from the filing text (exact same digits, units, and wording).
- STRICTLY FORBIDDEN words/phrases anywhere in the output: "Apply", "Avoid", "Subscribe", "Bullish", "Listing gain", and any investment advice or buy/sell/hold recommendation.
- Do NOT give legal, financial, tax, or investment advice. Do NOT evaluate whether to invest.
- Output valid JSON only. No markdown fences, no commentary, no extra keys."""


def build_ipo_user_prompt(item: Any, pdf_text: str) -> str:
    """Build the user prompt for an IPO filing extraction."""
    truncated_text = (pdf_text or "")[:MAX_IPO_PDF_TEXT_CHARS]
    return (
        "Extract a factual summary of this Indian IPO filing.\n\n"
        "Regulator: SEBI\n"
        f"Company: {getattr(item, 'company_name', None) or getattr(item, 'title', '')}\n"
        f"Filing type hint: {getattr(item, 'filing_type', None) or 'Not specified'}\n"
        f"Filing date: {getattr(item, 'date', '')}\n"
        f"Detail URL: {getattr(item, 'detail_url', None) or 'N/A'}\n"
        f"Filing PDF URL: {getattr(item, 'pdf_url', '')}\n\n"
        "FILING TEXT START\n"
        f"{truncated_text}\n"
        "FILING TEXT END\n\n"
        "Return the strict JSON object now."
    )


_FORBIDDEN_IPO_RE = re.compile(
    r"\b(?:"
    r"apply(?:ing|ies|ied)?"
    r"|avoid(?:ing|s|ed)?"
    r"|subscribe(?:s|d|ing)?"
    r"|bullish"
    r"|listing\s+gains?"
    r"|strong\s+(?:buy|sell)"
    r"|(?:buy|sell)\s+now"
    r"|we\s+recommend"
    r"|you\s+should\s+(?:buy|sell|invest|hold|apply|subscribe)"
    r"|investors?\s+should\s+(?:buy|sell|invest|hold|apply|subscribe)"
    r"|recommend(?:ed|ing)?\s+"
    r"(?:buying|selling|investing|holding|applying|subscribing|to\s+buy|to\s+sell|a\s+buy|a\s+sell)"
    r")\b",
    re.IGNORECASE,
)


def _clean_string(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _clean_bullet(value: Any) -> str:
    text = _clean_string(value)
    text = re.sub(r"^\s*(?:[-*•‣▪◦]+|\d+[.)])\s*", "", text)
    return text.strip()


def _clean_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [line for line in value.splitlines() if line.strip()]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = [value]
    cleaned: list[str] = []
    for item in items:
        text = _clean_bullet(item)
        if text:
            cleaned.append(text)
    return cleaned


def normalize_filing_type(value: Any, fallback: str = "") -> str:
    """Normalize a filing type label to one of the six allowed values."""
    raw = _clean_string(value)
    lowered = raw.casefold()

    aliases = {
        "drhp": "DRHP",
        "draft red herring prospectus": "DRHP",
        "udrhp": "UDRHP",
        "updated drhp": "UDRHP",
        "updated draft red herring prospectus": "UDRHP",
        "rhp": "RHP",
        "red herring prospectus": "RHP",
        "abridged prospectus": "Abridged Prospectus",
        "draft abridged prospectus": "Draft Abridged Prospectus",
        "addendum/corrigendum": "Addendum/Corrigendum",
        "addendum": "Addendum/Corrigendum",
        "corrigendum": "Addendum/Corrigendum",
    }
    if lowered in aliases:
        return aliases[lowered]
    for allowed in ALLOWED_FILING_TYPES:
        if lowered == allowed.casefold():
            return allowed

    fallback_raw = _clean_string(fallback)
    if fallback_raw:
        fallback_key = fallback_raw.casefold()
        if fallback_key in aliases:
            return aliases[fallback_key]
        for allowed in ALLOWED_FILING_TYPES:
            if fallback_key == allowed.casefold():
                return allowed
    raise ValueError(f"Unsupported IPO filing_type: {raw!r}")


def _normalize_financials(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if isinstance(value, (str, dict)):
        items = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError("key_financials must be a list")

    result: list[dict[str, str]] = []
    for raw_item in items:
        if raw_item is None:
            continue
        if isinstance(raw_item, dict):
            period = _clean_string(
                raw_item.get("period")
                or raw_item.get("year")
                or raw_item.get("fiscal_year")
                or ""
            )
            revenue = _clean_string(
                raw_item.get("revenue")
                or raw_item.get("revenue_from_operations")
                or ""
            )
            ebitda = _clean_string(raw_item.get("ebitda") or "")
            pat = _clean_string(
                raw_item.get("pat")
                or raw_item.get("profit_after_tax")
                or raw_item.get("net_profit")
                or ""
            )
            if not any((period, revenue, ebitda, pat)):
                continue
            result.append(
                {
                    "period": period,
                    "revenue": revenue,
                    "ebitda": ebitda,
                    "pat": pat,
                }
            )
        else:
            summary = _clean_string(raw_item)
            if summary:
                result.append(
                    {
                        "period": "",
                        "revenue": "",
                        "ebitda": "",
                        "pat": "",
                        "summary": summary,
                    }
                )
    return result


def validate_ipo_extraction(
    data: dict[str, Any],
    fallback_company_name: str = "",
    fallback_filing_type: str = "",
) -> dict[str, Any]:
    """Validate and normalize an IPO extraction payload into strict schema."""
    if not isinstance(data, dict):
        raise ValueError("IPO extraction must be a JSON object")

    company_name = _clean_string(data.get("company_name")) or _clean_string(
        fallback_company_name
    )
    if not company_name:
        raise ValueError("company_name is required")

    filing_type = normalize_filing_type(
        data.get("filing_type"), fallback=fallback_filing_type
    )

    raw_issue_structure = data.get("issue_structure")
    if isinstance(raw_issue_structure, dict):
        issue_structure = "; ".join(
            f"{_clean_string(key)}: {_clean_string(val)}"
            for key, val in raw_issue_structure.items()
            if _clean_string(key) and _clean_string(val)
        )
    else:
        issue_structure = _clean_string(raw_issue_structure)
    if not issue_structure:
        issue_structure = "Not disclosed in provided text"

    objects = _clean_list(data.get("objects_of_the_issue"))
    if not objects:
        objects = ["Not disclosed in provided text"]

    key_financials = _normalize_financials(data.get("key_financials"))

    top_risks = _clean_list(data.get("top_risks"))[:3]
    if not top_risks:
        top_risks = ["Not disclosed in provided text"]

    litigation_summary = _clean_string(data.get("litigation_summary"))
    if not litigation_summary:
        litigation_summary = "None disclosed in provided text"

    raw_numbers = data.get("numbers_mentioned", [])
    if raw_numbers is None:
        raw_numbers = []
    if isinstance(raw_numbers, (str, int, float)):
        raw_numbers = [raw_numbers]
    if not isinstance(raw_numbers, list):
        raise ValueError("numbers_mentioned must be a list")
    numbers: list[str] = []
    seen_numbers: set[str] = set()
    for item in raw_numbers:
        cleaned = _clean_string(item)
        if cleaned and cleaned.casefold() not in seen_numbers:
            seen_numbers.add(cleaned.casefold())
            numbers.append(cleaned)

    summary: dict[str, Any] = {
        "company_name": company_name,
        "filing_type": filing_type,
        "issue_structure": issue_structure,
        "objects_of_the_issue": objects,
        "key_financials": key_financials,
        "top_risks": top_risks,
        "litigation_summary": litigation_summary,
        "numbers_mentioned": numbers,
    }

    text_to_check_parts: list[str] = [
        company_name,
        filing_type,
        issue_structure,
        litigation_summary,
        *objects,
        *top_risks,
    ]
    for entry in key_financials:
        text_to_check_parts.extend(
            value for value in entry.values() if isinstance(value, str)
        )
    text_to_check = " ".join(text_to_check_parts)
    if _FORBIDDEN_IPO_RE.search(text_to_check):
        raise ValueError("IPO summary contained forbidden advisory language")

    return summary
