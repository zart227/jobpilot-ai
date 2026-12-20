"""Watch the dedicated Upwork Chrome and keep its memory and CPU in bounds."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.services.upwork_chrome_guard import (
    ChromeGuardLimits,
    ChromeGuardSnapshot,
    ChromeProcess,
    cdp_busy_marker_held,
    decide_chrome_guard_action,
    select_tabs_to_close,
    summarize_profile_chrome,
)

LOG_PATH = ROOT / "data" / "upwork_chrome_watchdog.log"
DEFAULT_PID_FILE = ROOT / "data" / "upwork_chrome_watchdog.pid"
DEFAULT_PROFILE = ROOT / "data" / "upwork_chrome_profile"
DEFAULT_LOCK = ROOT / "data" / "upwork_cdp.lock"


def _log(message: str, **fields: object) -> None:
    parts = [message]
    for key, value in fields.items():
        parts.append(f"{key}={value}")
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + " ".join(parts)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    print(line, flush=True)


def _limits_from_settings() -> tuple[ChromeGuardLimits, int]:
    settings = get_settings()
    limits = ChromeGuardLimits(
        warn_memory_mb=float(settings.upwork_chrome_memory_warn_mb),
        limit_memory_mb=float(settings.upwork_chrome_memory_limit_mb),
        max_idle_tabs=int(settings.upwork_chrome_max_idle_tabs),
        cpu_limit_percent=float(settings.upwork_chrome_cpu_limit_percent),
        cpu_strikes_before_restart=2,
        restart_cooldown_seconds=float(settings.upwork_chrome_restart_cooldown_seconds),
    )
    return limits, int(settings.upwork_chrome_watchdog_interval_seconds)


def _list_chrome_processes() -> list[dict[str, Any]]:
    command = (
        "$rows = @(Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | ForEach-Object {"
        "  $proc = Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue;"
        "  if (-not $proc) { return }"
        "  [pscustomobject]@{"
        "    pid = $_.ProcessId;"
        "    command_line = $_.CommandLine;"
        "    working_set_mb = [math]::Round($proc.WorkingSet64 / 1MB, 1);"
        "    cpu_seconds = [double]$proc.CPU"
        "  }"
        "});"
        "if ($rows.Count -eq 0) { '[]' } else { $rows | ConvertTo-Json -Compress }"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "chrome process list failed")
    raw = completed.stdout.strip() or "[]"
    parsed = json.loads(raw)
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return parsed
    return []


def _cdp_tabs(port: int) -> list[dict[str, Any]]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _close_tab(port: int, tab_id: str) -> None:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/json/close/{tab_id}",
            timeout=3,
        ):
            return
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _log("tab close failed", tab_id=tab_id, error=type(exc).__name__)


def _cdp_lock_held(path: Path) -> bool:
    if cdp_busy_marker_held(path):
        return True
    if not path.exists():
        return False
    handle = path.open("r+b")
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return False
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


def _restart_profile_chrome(port: int, profile_dir: Path) -> None:
    script = ROOT / "scripts" / "start_upwork_chrome.ps1"
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-Restart",
            "-SkipWatchdog",
            "-Port",
            str(port),
            "-ProfileDir",
            str(profile_dir),
            "-Url",
            "about:blank",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "restart failed").strip()
        raise RuntimeError(detail[:120])


def _write_pid_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()), encoding="utf-8")


def run_watchdog(*, port: int, profile_dir: Path, lock_path: Path, pid_file: Path) -> None:
    limits, interval = _limits_from_settings()
    _write_pid_file(pid_file)
    previous_cpu: dict[int, float] = {}
    previous_sample_at = time.monotonic()
    cpu_strikes = 0
    last_restart_at = 0.0
    cpu_count = max(1, os.cpu_count() or 1)
    _log(
        "watchdog started",
        port=port,
        warn_mb=limits.warn_memory_mb,
        limit_mb=limits.limit_memory_mb,
        interval=interval,
    )
    while True:
        now = time.monotonic()
        elapsed = max(0.001, now - previous_sample_at)
        raw_processes = _list_chrome_processes()
        processes: list[ChromeProcess] = []
        current_cpu: dict[int, float] = {}
        for item in raw_processes:
            pid = int(item.get("pid") or 0)
            cpu_seconds = float(item.get("cpu_seconds") or 0.0)
            current_cpu[pid] = cpu_seconds
            previous = previous_cpu.get(pid)
            cpu_percent = 0.0
            if previous is not None:
                cpu_percent = max(0.0, (cpu_seconds - previous) / elapsed / cpu_count * 100.0)
            processes.append(
                ChromeProcess(
                    pid=pid,
                    command_line=str(item.get("command_line") or ""),
                    working_set_mb=float(item.get("working_set_mb") or 0.0),
                    cpu_percent=cpu_percent,
                )
            )
        previous_cpu = current_cpu
        previous_sample_at = now

        summary = summarize_profile_chrome(processes, str(profile_dir))
        tabs = _cdp_tabs(port)
        page_tabs = [tab for tab in tabs if tab.get("type") == "page"]
        lock_held = _cdp_lock_held(lock_path)
        if summary.cpu_percent >= limits.cpu_limit_percent:
            cpu_strikes += 1
        else:
            cpu_strikes = 0
        snapshot = ChromeGuardSnapshot(
            running=summary.process_count > 0,
            memory_mb=summary.memory_mb,
            cpu_percent=summary.cpu_percent,
            tab_count=len(page_tabs),
            lock_held=lock_held,
            cpu_strikes=cpu_strikes,
            seconds_since_restart=(now - last_restart_at) if last_restart_at else 10_000.0,
        )
        action = decide_chrome_guard_action(snapshot, limits)
        if action != "ok":
            _log(
                "chrome sample",
                action=action,
                processes=summary.process_count,
                memory_mb=summary.memory_mb,
                cpu_percent=summary.cpu_percent,
                tabs=len(page_tabs),
                lock_held=lock_held,
            )
        if action == "trim_tabs":
            for tab_id in select_tabs_to_close(tabs, keep=limits.max_idle_tabs):
                _close_tab(port, tab_id)
        elif action == "restart":
            _log("restarting profile chrome", memory_mb=summary.memory_mb, cpu_percent=summary.cpu_percent)
            _restart_profile_chrome(port, profile_dir)
            last_restart_at = time.monotonic()
            cpu_strikes = 0
            previous_cpu = {}
        time.sleep(interval)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=9222)
    parser.add_argument("--profile-dir", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--lock-path", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--pid-file", type=Path, default=DEFAULT_PID_FILE)
    args = parser.parse_args()
    try:
        run_watchdog(
            port=args.port,
            profile_dir=args.profile_dir,
            lock_path=args.lock_path,
            pid_file=args.pid_file,
        )
    except KeyboardInterrupt:
        _log("watchdog stopped")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
