"""CLI entry point for regwatch-india.

Usage:
    python -m src.main [--source rbi|sebi_ipo] [--dry-run] [--limit N]
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

from .adapters.base import CircularItem, RegulatorAdapter
from .adapters.rbi import RBIAdapter
from .adapters.sebi_ipo import (
    MAX_PAGES as SEBI_IPO_MAX_PAGES,
    MAX_PDF_BYTES as SEBI_IPO_MAX_PDF_BYTES,
    SEBIIPOAdapter,
)
from .llm_extractor import LLMExtractor
from .notifiers.base import Notifier
from .notifiers.telegram import (
    TelegramNotifier,
    format_ipo_telegram_message,
    format_telegram_message,
)
from .notifiers.whatsapp import WhatsAppNotifier
from .pdf_parser import (
    MAX_PAGES,
    NotAPdfError,
    PdfTooLargeError,
    download_pdf,
    extract_text_from_bytes,
)
from .state import DEFAULT_STATE_PATH, State
from .verifier import apply_verification

logger = logging.getLogger(__name__)

SUPPORTED_SOURCES = ("rbi", "sebi_ipo")


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()


def build_adapters(source: str = "rbi") -> list[RegulatorAdapter]:
    """Return enabled regulator adapters for the selected source.

    ``rbi`` polls RBI circular notifications; ``sebi_ipo`` polls SEBI Public
    Issues (IPO) filings. To add another regulator, implement a
    ``RegulatorAdapter`` subclass and extend this switch.
    """
    if source == "rbi":
        return [RBIAdapter()]
    if source == "sebi_ipo":
        return [SEBIIPOAdapter()]
    raise ValueError(f"Unsupported source {source!r}; expected one of {SUPPORTED_SOURCES}")


def build_notifiers(source: str = "rbi", dry_run: bool = False) -> list[Notifier]:
    """Build configured notifiers (WhatsApp remains disabled by default)."""
    notifiers: list[Notifier] = []

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if source == "sebi_ipo":
        chat_id = os.getenv("TELEGRAM_IPO_CHAT_ID", "").strip()
        if not chat_id and dry_run:
            # Only previews may fall back to the general chat id; live IPO
            # alerts must never leak into the RBI channel.
            chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        telegram = TelegramNotifier(
            token=token,
            chat_id=chat_id,
            formatter=format_ipo_telegram_message,
        )
    else:
        telegram = TelegramNotifier(token=token)

    if telegram.configured:
        notifiers.append(telegram)
    else:
        if source == "sebi_ipo":
            logger.warning(
                "Telegram IPO notifier not configured (missing token or TELEGRAM_IPO_CHAT_ID)"
            )
        else:
            logger.warning("Telegram notifier not configured (missing token/chat id)")

    whatsapp = WhatsAppNotifier()
    if whatsapp.enabled:
        notifiers.append(whatsapp)

    return notifiers


def process_circular(
    item: CircularItem,
    extractor: LLMExtractor,
    notifiers: Sequence[Notifier],
    dry_run: bool,
    source: str = "rbi",
) -> tuple[bool, str]:
    """Process one circular or filing.

    Returns ``(handled, status)`` where ``handled`` means the item reached a
    terminal outcome (alert delivered, or permanent skip such as a scanned
    PDF) and may be recorded in state. Transient failures return ``False`` so
    the circular is retried on the next run.
    """
    max_pages = SEBI_IPO_MAX_PAGES if source == "sebi_ipo" else MAX_PAGES
    download_kwargs: dict[str, int] = {}
    if source == "sebi_ipo":
        download_kwargs["max_bytes"] = SEBI_IPO_MAX_PDF_BYTES

    try:
        pdf_bytes = download_pdf(item.pdf_url, **download_kwargs)
    except PdfTooLargeError as exc:
        logger.warning(
            "Skipping %r: PDF exceeds conservative size limit (%s)", item.title, exc
        )
        return True, "skipped_too_large"
    except NotAPdfError as exc:
        logger.warning(
            "Skipping %r: download URL returned HTML instead of a PDF (%s)",
            item.title,
            exc,
        )
        return False, "not_pdf"
    except Exception as exc:
        logger.warning("Skipping %r: PDF download failed (%s)", item.title, exc)
        return False, "download_failed"

    raw_text = extract_text_from_bytes(pdf_bytes, max_pages=max_pages)
    if not raw_text.strip():
        logger.warning("Skipping %r: PDF has no extractable text (empty/scanned)", item.title)
        return True, "skipped_no_text"

    try:
        summary = extractor.extract(item, raw_text)
    except Exception as exc:
        logger.warning("Skipping %r: LLM extraction failed (%s)", item.title, exc)
        return False, "extraction_failed"

    summary, verification = apply_verification(summary, raw_text)
    if verification.unverified:
        logger.warning(
            "Dropped %d unverified number(s) for %r: %s",
            len(verification.unverified),
            item.title,
            ", ".join(verification.unverified),
        )
    summary["title"] = summary.get("title") or item.title
    summary["regulator"] = item.regulator
    summary["source"] = source
    summary["filing_date"] = item.date
    metadata = item.metadata or {}
    summary["metadata"] = metadata
    if item.company_name:
        summary["company_name"] = summary.get("company_name") or item.company_name
    if item.filing_type:
        summary["filing_type"] = summary.get("filing_type") or item.filing_type
    if metadata.get("full_filing_url"):
        summary["full_filing_url"] = metadata["full_filing_url"]
    if metadata.get("abridged_url"):
        summary["abridged_pdf_url"] = metadata["abridged_url"]

    if dry_run:
        if source == "sebi_ipo":
            print(format_ipo_telegram_message(summary, item.pdf_url))
        else:
            print(format_telegram_message(summary, item.pdf_url))
        print()
        print("=" * 72)
        print()
        return False, "dry_run"

    if not notifiers:
        logger.error("No notifier configured; cannot send alert for %r", item.title)
        return False, "no_notifier"

    delivered = False
    for notifier in notifiers:
        try:
            if notifier.send_alert(summary, item.pdf_url):
                delivered = True
            else:
                logger.warning(
                    "Notifier %s did not send alert for %r",
                    type(notifier).__name__,
                    item.title,
                )
        except Exception as exc:
            logger.warning(
                "Notifier %s raised for %r: %s",
                type(notifier).__name__,
                item.title,
                exc,
            )

    if delivered:
        return True, "alerted"
    return False, "delivery_failed"


def run(
    dry_run: bool = False,
    limit: Optional[int] = None,
    state_path: Optional[os.PathLike[str] | str] = None,
    adapters: Optional[Sequence[RegulatorAdapter]] = None,
    extractor: Optional[LLMExtractor] = None,
    notifiers: Optional[Sequence[Notifier]] = None,
    source: str = "rbi",
) -> int:
    """Run one polling cycle. Returns a process exit code."""
    _load_dotenv()

    if source not in SUPPORTED_SOURCES:
        raise ValueError(f"Unsupported source {source!r}; expected one of {SUPPORTED_SOURCES}")

    state_file = Path(state_path) if state_path is not None else DEFAULT_STATE_PATH
    state = State.load(state_file)
    adapters = list(adapters) if adapters is not None else build_adapters(source)
    if extractor is None:
        profile = "sebi_ipo" if source == "sebi_ipo" else "rbi"
        extractor = LLMExtractor(profile=profile)
    if notifiers is None:
        notifiers = build_notifiers(source=source, dry_run=dry_run)
    else:
        notifiers = list(notifiers)

    if limit is not None and limit <= 0:
        logger.info("Limit is %s; nothing to process", limit)
        return 0

    if not dry_run and not notifiers:
        if source == "sebi_ipo":
            logger.error(
                "No notifiers configured. Set TELEGRAM_BOT_TOKEN and TELEGRAM_IPO_CHAT_ID."
            )
        else:
            logger.error(
                "No notifiers configured. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
            )
        return 1

    attempted = 0
    delivered_count = 0
    seen_this_run: set[str] = set()

    for adapter in adapters:
        try:
            items = adapter.fetch()
        except Exception as exc:
            logger.error("%s adapter fetch failed: %s", getattr(adapter, "name", adapter), exc)
            continue

        logger.info("%s adapter returned %d circular(s)", getattr(adapter, "name", adapter), len(items))

        for item in items:
            key = state.key_for(item)
            if key in seen_this_run or state.is_seen(item):
                continue
            if limit is not None and attempted >= limit:
                break

            attempted += 1
            seen_this_run.add(key)

            handled, status = process_circular(
                item, extractor, notifiers, dry_run, source=source
            )
            logger.info("Circular %r -> %s", item.title, status)

            if dry_run:
                continue

            if handled:
                state.mark_seen(item, status=status)
                try:
                    if state.save():
                        logger.info("State updated (%s)", state_file)
                except OSError as exc:
                    logger.error("Failed to save state: %s", exc)
                if status == "alerted":
                    delivered_count += 1

        if limit is not None and attempted >= limit:
            break

    logger.info(
        "Run complete: processed=%d alerted=%d dry_run=%s",
        attempted,
        delivered_count,
        dry_run,
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="regwatch-india",
        description="Monitor Indian regulatory circulars and send verified alerts.",
    )
    parser.add_argument(
        "--source",
        choices=SUPPORTED_SOURCES,
        default="rbi",
        help="Regulator/source to poll (default: rbi).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print formatted alerts to stdout without sending or updating state.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Process at most N new circulars in this run.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    try:
        return run(dry_run=args.dry_run, limit=args.limit, source=args.source)
    except Exception:
        logger.exception("Unexpected fatal error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
