"""Read and cache the remaining Upwork Connects balance.

The history page shows the current balance as a standalone ``N Connects`` line.
Ledger rows such as ``Spent 14 Connects`` are ignored so a proposal success
message cannot pick a transaction amount instead of the leftover balance.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from app.config import Settings, get_settings

logger = structlog.get_logger(__name__)

CONNECTS_HISTORY_URL = "https://www.upwork.com/nx/plans/connects/history/"
_AVAILABLE_CONNECTS_RE = re.compile(
    r"(?:available\s+connects|connects\s+available)\s*[:\-]?\s*(\d+)",
    re.IGNORECASE,
)
_STANDALONE_CONNECTS_RE = re.compile(r"(?im)^\s*(\d+)\s+connects?\s*$")


def parse_upwork_connects_remaining(body: str) -> int | None:
    """Return the leftover Connects count from visible Upwork page text."""
    if not body:
        return None
    available = _AVAILABLE_CONNECTS_RE.search(body)
    if available:
        return int(available.group(1))
    standalone = _STANDALONE_CONNECTS_RE.search(body)
    if standalone:
        return int(standalone.group(1))
    return None


def _state_path(settings: Settings) -> Path:
    return Path(settings.upwork_connects_state_file)


def load_upwork_connects_remaining(settings: Settings | None = None) -> int | None:
    settings = settings or get_settings()
    path = _state_path(settings)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read Upwork connects cache", path=str(path), error=str(exc))
        return None
    remaining = data.get("connects_remaining") if isinstance(data, dict) else None
    if remaining is None:
        return None
    try:
        return int(remaining)
    except (TypeError, ValueError):
        return None


def save_upwork_connects_remaining(
    remaining: int,
    settings: Settings | None = None,
) -> None:
    settings = settings or get_settings()
    path = _state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "connects_remaining": int(remaining),
        "checked_at": datetime.now(UTC).isoformat(),
    }
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.warning("Failed to write Upwork connects cache", path=str(path), error=str(exc))


def upwork_connects_fields(remaining: int | None) -> dict[str, int]:
    if remaining is None:
        return {}
    return {"connects_remaining": int(remaining)}
