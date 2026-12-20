from __future__ import annotations

from pathlib import Path

from app.services.upwork_chrome_guard import (
    ChromeGuardLimits,
    ChromeGuardSnapshot,
    ChromeProcess,
    decide_chrome_guard_action,
    select_tabs_to_close,
    summarize_profile_chrome,
)

ROOT = Path(__file__).resolve().parents[1]
PROFILE = r"C:\Projects\jobpilot-ai\data\upwork_chrome_profile"


def _limits() -> ChromeGuardLimits:
    return ChromeGuardLimits(
        warn_memory_mb=1536,
        limit_memory_mb=2560,
        max_idle_tabs=1,
        cpu_limit_percent=85,
        cpu_strikes_before_restart=2,
        restart_cooldown_seconds=300,
    )


def test_summarize_profile_chrome_ignores_personal_chrome() -> None:
    processes = [
        ChromeProcess(
            pid=11,
            command_line=r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir=C:\Users\me\AppData\Local\Google\Chrome\User Data',
            working_set_mb=4200,
            cpu_percent=40,
        ),
        ChromeProcess(
            pid=22,
            command_line=rf'"C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir={PROFILE} --remote-debugging-port=9222',
            working_set_mb=380,
            cpu_percent=4,
        ),
        ChromeProcess(
            pid=23,
            command_line=rf'"C:\Program Files\Google\Chrome\Application\chrome.exe" --type=renderer --user-data-dir={PROFILE}',
            working_set_mb=510,
            cpu_percent=6,
        ),
    ]

    summary = summarize_profile_chrome(processes, PROFILE)

    assert summary.process_count == 2
    assert summary.memory_mb == 890
    assert summary.cpu_percent == 10
    assert summary.pids == (22, 23)


def test_guard_holds_while_cdp_lock_is_busy() -> None:
    snapshot = ChromeGuardSnapshot(
        running=True,
        memory_mb=4000,
        cpu_percent=95,
        tab_count=4,
        lock_held=True,
        cpu_strikes=3,
        seconds_since_restart=1000,
    )

    assert decide_chrome_guard_action(snapshot, _limits()) == "hold"


def test_guard_trims_extra_idle_tabs_before_restart() -> None:
    snapshot = ChromeGuardSnapshot(
        running=True,
        memory_mb=900,
        cpu_percent=8,
        tab_count=3,
        lock_held=False,
        cpu_strikes=0,
        seconds_since_restart=1000,
    )

    assert decide_chrome_guard_action(snapshot, _limits()) == "trim_tabs"


def test_guard_restarts_bloated_idle_chrome_after_tabs_are_minimal() -> None:
    snapshot = ChromeGuardSnapshot(
        running=True,
        memory_mb=3000,
        cpu_percent=12,
        tab_count=1,
        lock_held=False,
        cpu_strikes=0,
        seconds_since_restart=1000,
    )

    assert decide_chrome_guard_action(snapshot, _limits()) == "restart"


def test_guard_waits_out_restart_cooldown() -> None:
    snapshot = ChromeGuardSnapshot(
        running=True,
        memory_mb=3000,
        cpu_percent=12,
        tab_count=1,
        lock_held=False,
        cpu_strikes=0,
        seconds_since_restart=30,
    )

    assert decide_chrome_guard_action(snapshot, _limits()) == "observe"


def test_guard_restarts_after_sustained_cpu() -> None:
    snapshot = ChromeGuardSnapshot(
        running=True,
        memory_mb=800,
        cpu_percent=92,
        tab_count=1,
        lock_held=False,
        cpu_strikes=2,
        seconds_since_restart=1000,
    )

    assert decide_chrome_guard_action(snapshot, _limits()) == "restart"


def test_select_tabs_to_close_keeps_one_page_and_skips_workers() -> None:
    tabs = [
        {"id": "worker", "type": "service_worker", "url": "https://www.upwork.com/sw.js"},
        {"id": "keep", "type": "page", "url": "about:blank"},
        {"id": "extra", "type": "page", "url": "https://www.upwork.com/nx/search/jobs/"},
        {"id": "devtools", "type": "page", "url": "devtools://devtools/bundled/inspector.html"},
    ]

    assert select_tabs_to_close(tabs, keep=1) == ["extra", "devtools"]


def test_idle_keeper_tab_goes_to_blank_page() -> None:
    source = (ROOT / "app" / "services" / "upwork_browser.py").read_text(encoding="utf-8")
    start = source.index("async def _keep_last_cdp_page")
    end = source.index("async def _close_tracked_cdp_pages")
    keeper = source[start:end]

    assert "about:blank" in keeper
    assert "HOME_URL" not in keeper


def test_watchdog_treats_fresh_busy_marker_as_held_lock(tmp_path: Path) -> None:
    from scripts.upwork_chrome_watchdog import _cdp_lock_held

    lock_path = tmp_path / "upwork_cdp.lock"
    lock_path.write_bytes(b"0")
    busy_path = tmp_path / "upwork_cdp.busy"
    busy_path.write_text("busy", encoding="utf-8")

    assert _cdp_lock_held(lock_path) is True


def test_watchdog_ignores_stale_busy_marker(tmp_path: Path) -> None:
    import os
    import time

    from scripts.upwork_chrome_watchdog import _cdp_lock_held

    lock_path = tmp_path / "upwork_cdp.lock"
    lock_path.write_bytes(b"0")
    busy_path = tmp_path / "upwork_cdp.busy"
    busy_path.write_text("busy", encoding="utf-8")
    stale = time.time() - 3600
    os.utime(busy_path, (stale, stale))

    assert _cdp_lock_held(lock_path) is False


def test_start_script_launches_chrome_without_extensions_and_starts_watchdog() -> None:
    script = (ROOT / "scripts" / "start_upwork_chrome.ps1").read_text(encoding="utf-8")

    for flag in (
        "--disable-extensions",
        "--disable-background-mode",
        "--disable-sync",
        "--renderer-process-limit=4",
        "--disk-cache-size=52428800",
        "--js-flags=--max-old-space-size=768",
    ):
        assert flag in script
    assert "upwork_chrome_watchdog.py" in script
    assert "-Restart" in script or "$Restart" in script
