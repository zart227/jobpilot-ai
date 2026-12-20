"""Decide when the dedicated Upwork Chrome should trim tabs or restart.

The watchdog only looks at the JobPilot profile. Personal Chrome stays untouched.
While scrape, inbox or send holds the CDP lock, the guard records usage and waits.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

CDP_BUSY_MAX_AGE_SECONDS = 900.0

ChromeGuardAction = Literal["idle", "ok", "observe", "hold", "trim_tabs", "restart"]


@dataclass(frozen=True)
class ChromeProcess:
    pid: int
    command_line: str
    working_set_mb: float
    cpu_percent: float


@dataclass(frozen=True)
class ProfileChromeSummary:
    process_count: int
    memory_mb: float
    cpu_percent: float
    pids: tuple[int, ...]


@dataclass(frozen=True)
class ChromeGuardLimits:
    warn_memory_mb: float
    limit_memory_mb: float
    max_idle_tabs: int
    cpu_limit_percent: float
    cpu_strikes_before_restart: int
    restart_cooldown_seconds: float


@dataclass(frozen=True)
class ChromeGuardSnapshot:
    running: bool
    memory_mb: float
    cpu_percent: float
    tab_count: int
    lock_held: bool
    cpu_strikes: int
    seconds_since_restart: float


def _normalize_path(value: str) -> str:
    return value.replace("/", "\\").rstrip("\\").casefold()


def command_line_uses_profile(command_line: str, profile_dir: str) -> bool:
    """Return True when a Chrome command line belongs to the JobPilot profile."""
    if not command_line or not profile_dir:
        return False
    return _normalize_path(profile_dir) in _normalize_path(command_line)


def summarize_profile_chrome(
    processes: list[ChromeProcess],
    profile_dir: str,
) -> ProfileChromeSummary:
    """Add memory and CPU for Chrome processes that use the JobPilot profile."""
    matched = [
        process
        for process in processes
        if command_line_uses_profile(process.command_line, profile_dir)
    ]
    return ProfileChromeSummary(
        process_count=len(matched),
        memory_mb=round(sum(process.working_set_mb for process in matched), 1),
        cpu_percent=round(sum(process.cpu_percent for process in matched), 1),
        pids=tuple(process.pid for process in matched),
    )


def decide_chrome_guard_action(
    snapshot: ChromeGuardSnapshot,
    limits: ChromeGuardLimits,
) -> ChromeGuardAction:
    """Choose the next watchdog action from a single resource snapshot."""
    if not snapshot.running:
        return "idle"
    if snapshot.lock_held:
        return "hold"
    if snapshot.tab_count > limits.max_idle_tabs:
        return "trim_tabs"
    over_memory = snapshot.memory_mb >= limits.limit_memory_mb
    over_cpu = snapshot.cpu_strikes >= limits.cpu_strikes_before_restart
    if over_memory or over_cpu:
        if snapshot.seconds_since_restart < limits.restart_cooldown_seconds:
            return "observe"
        return "restart"
    if snapshot.memory_mb >= limits.warn_memory_mb:
        return "observe"
    return "ok"


def cdp_busy_path(lock_path: Path) -> Path:
    """Sidecar file the host watchdog can see when Docker holds the CDP lock."""
    return lock_path.with_name(f"{lock_path.stem}.busy")


def write_cdp_busy_marker(lock_path: Path) -> None:
    """Record that scrape, inbox or send currently owns the Upwork Chrome session."""
    path = cdp_busy_path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("busy", encoding="utf-8")


def clear_cdp_busy_marker(lock_path: Path) -> None:
    """Drop the sidecar busy marker after the CDP session is released."""
    path = cdp_busy_path(lock_path)
    try:
        path.unlink()
    except FileNotFoundError:
        return


def cdp_busy_marker_held(
    lock_path: Path,
    *,
    max_age_seconds: float = CDP_BUSY_MAX_AGE_SECONDS,
) -> bool:
    """Return True while a fresh busy marker says the Chrome session is in use."""
    path = cdp_busy_path(lock_path)
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    return 0 <= age <= max_age_seconds


def select_tabs_to_close(tabs: list[dict[str, Any]], *, keep: int = 1) -> list[str]:
    """Return CDP page ids that can be closed while keeping the idle tab budget."""
    pages = [
        tab
        for tab in tabs
        if tab.get("type") == "page" and isinstance(tab.get("id"), str) and tab.get("id")
    ]
    if keep < 1 or len(pages) <= keep:
        return []

    kept: list[str] = []
    for tab in pages:
        if tab.get("url") == "about:blank":
            kept.append(str(tab["id"]))
            if len(kept) >= keep:
                break
    if len(kept) < keep:
        for tab in pages:
            tab_id = str(tab["id"])
            if tab_id not in kept:
                kept.append(tab_id)
            if len(kept) >= keep:
                break
    return [str(tab["id"]) for tab in pages if str(tab["id"]) not in kept]
