from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_main_start_script_checks_runtime_restarts_running_and_starts_watchdog() -> None:
    script = (ROOT / "scripts" / "start-jobpilot.ps1").read_text(encoding="utf-8-sig")

    assert "Write-JobPilotRuntimeState" in script
    assert "Get-JobPilotRuntimeState" in script
    assert "Restart-ComposeServices" in script
    assert "upwork_chrome_watchdog.py" in script
    assert "Test-WatchdogRunning" in script
    assert "-RestartWatchdog" in script
    assert "Сторож Chrome" in script
    assert "start_upwork_chrome.ps1" in script


def test_chrome_start_script_can_restart_watchdog() -> None:
    script = (ROOT / "scripts" / "start_upwork_chrome.ps1").read_text(encoding="utf-8-sig")

    assert "RestartWatchdog" in script
    assert "Stop-ChromeWatchdog" in script
    assert "upwork_chrome_watchdog.py" in script
