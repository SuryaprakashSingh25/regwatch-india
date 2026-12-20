"""Persistent SHA-256 deduplication state stored in ``data/state.json``."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .adapters.base import CircularItem

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_PATH = PROJECT_ROOT / "data" / "state.json"


def circular_hash(pdf_url: str, title: str) -> str:
    """Return a stable SHA-256 hash of ``pdf_url`` + ``title``."""
    payload = f"{(pdf_url or '').strip()}\n{(title or '').strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class State:
    """Deduplication state with atomic JSON persistence."""

    def __init__(self, path: Path, seen: Optional[dict[str, Any]] = None) -> None:
        self.path = Path(path)
        self.seen: dict[str, Any] = seen or {}
        self._dirty = False

    @classmethod
    def load(cls, path: Optional[os.PathLike[str] | str] = None) -> "State":
        state_path = Path(path) if path is not None else DEFAULT_STATE_PATH
        if not state_path.exists():
            return cls(state_path, {})
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read state file %s (%s); starting fresh", state_path, exc)
            return cls(state_path, {})

        if isinstance(raw, dict):
            seen = raw.get("seen", raw)
            if isinstance(seen, dict):
                return cls(state_path, seen)
        logger.warning("Invalid state file format in %s; starting fresh", state_path)
        return cls(state_path, {})

    @staticmethod
    def key_for(item: CircularItem) -> str:
        return circular_hash(item.pdf_url, item.title)

    def is_seen(self, item: CircularItem) -> bool:
        return self.key_for(item) in self.seen

    def mark_seen(self, item: CircularItem, status: str = "alerted") -> None:
        key = self.key_for(item)
        if key in self.seen:
            return
        self.seen[key] = {
            "regulator": item.regulator,
            "title": item.title,
            "date": item.date,
            "pdf_url": item.pdf_url,
            "status": status,
            "first_seen": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._dirty = True

    @property
    def dirty(self) -> bool:
        return self._dirty

    def save(self, force: bool = False) -> bool:
        """Persist state atomically. Returns True if the file was written."""
        if not self._dirty and not force:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"seen": self.seen}
        serialized = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

        directory = self.path.parent
        fd, tmp_name = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=str(directory))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(serialized)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        self._dirty = False
        return True
