param(
    [int]$Port = 9222,
    [string]$ProfileDir = "",
    [string]$Url = "https://www.upwork.com/ab/account-security/login",
    [switch]$Restart,
    [switch]$RestartWatchdog,
    [switch]$SkipWatchdog
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $ProfileDir) {
    $ProfileDir = Join-Path $root "data\upwork_chrome_profile"
}

$chromeCandidates = @(
    (Join-Path ${env:ProgramFiles} "Google\Chrome\Application\chrome.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
    (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
)
$chrome = $chromeCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
if (-not $chrome) {
    throw "Google Chrome не найден. Установите Chrome или укажите путь вручную."
}

New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null

function Test-CdpReady {
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/json/version" `
            -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200 -and $response.Content -match "webSocketDebuggerUrl"
    }
    catch {
        return $false
    }
}

function Get-ProfileChromeProcesses {
    @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object {
        $_.CommandLine -and
        $_.CommandLine.Contains($ProfileDir) -and
        $_.CommandLine -notmatch "--type="
    })
}

function Get-ProfileChromePids {
    @(Get-ProfileChromeProcesses | Select-Object -ExpandProperty ProcessId)
}

function Test-ProfileChromeHardened {
    $processes = @(Get-ProfileChromeProcesses)
    if ($processes.Count -eq 0) {
        return $false
    }
    foreach ($process in $processes) {
        if (-not $process.CommandLine.Contains("--disable-extensions")) {
            return $false
        }
        if (-not $process.CommandLine.Contains("--renderer-process-limit=4")) {
            return $false
        }
    }
    return $true
}

function Stop-ProfileChrome {
    $pids = Get-ProfileChromePids
    if ($pids.Count -eq 0) {
        return $false
    }
    Write-Host "Закрываю Chrome с профилем Upwork."
    $previousNative = $PSNativeCommandUseErrorActionPreference
    $PSNativeCommandUseErrorActionPreference = $false
    try {
        foreach ($procId in $pids) {
            & taskkill.exe /PID $procId /T /F *> $null
        }
    }
    finally {
        $PSNativeCommandUseErrorActionPreference = $previousNative
    }
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline) {
        if ((Get-ProfileChromePids).Count -eq 0) {
            return $true
        }
        Start-Sleep -Milliseconds 300
    }
    throw "Не удалось закрыть Chrome с профилем $ProfileDir."
}

function Start-ProfileChrome {
    $arguments = @(
        "--user-data-dir=$ProfileDir",
        "--remote-debugging-port=$Port",
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-component-extensions-with-background-pages",
        "--disable-background-networking",
        "--disable-background-mode",
        "--disable-sync",
        "--disable-default-apps",
        "--disable-translate",
        "--renderer-process-limit=4",
        "--disk-cache-size=52428800",
        "--media-cache-size=1048576",
        "--js-flags=--max-old-space-size=768",
        "--disable-features=Translate,MediaRouter,OptimizationHints,InterestFeedContentSuggestions",
        $Url
    )
    Start-Process -FilePath $chrome -ArgumentList $arguments | Out-Null
}

function Wait-CdpReady {
    param([int]$TimeoutSeconds = 15)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-CdpReady) {
            return $true
        }
        Start-Sleep -Milliseconds 400
    }
    return $false
}

function Test-WatchdogRunning {
    $pidFile = Join-Path $root "data\upwork_chrome_watchdog.pid"
    if (-not (Test-Path -LiteralPath $pidFile)) {
        return $false
    }
    $watchdogPid = (Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not $watchdogPid) {
        return $false
    }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$watchdogPid" -ErrorAction SilentlyContinue
    return [bool]($process -and $process.CommandLine -and $process.CommandLine.Contains("upwork_chrome_watchdog.py"))
}

function Stop-ChromeWatchdog {
    $pidFile = Join-Path $root "data\upwork_chrome_watchdog.pid"
    if (-not (Test-Path -LiteralPath $pidFile)) {
        return $false
    }
    $watchdogPid = (Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    $stopped = $false
    if ($watchdogPid) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$watchdogPid" -ErrorAction SilentlyContinue
        if ($process -and $process.CommandLine -and $process.CommandLine.Contains("upwork_chrome_watchdog.py")) {
            Write-Host "Останавливаю сторож памяти Upwork Chrome."
            Stop-Process -Id ([int]$watchdogPid) -Force -ErrorAction SilentlyContinue
            $stopped = $true
        }
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    return $stopped
}

function Start-ChromeWatchdog {
    if (Test-WatchdogRunning) {
        Write-Host "Сторож памяти Upwork Chrome уже запущен."
        return
    }
    $python = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $python)) {
        $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
        if (-not $pythonCmd) {
            throw "Python не найден: сторож памяти Upwork Chrome не запущен."
        }
        $python = $pythonCmd.Source
    }
    $script = Join-Path $root "scripts\upwork_chrome_watchdog.py"
    $out = Join-Path $root "data\upwork_chrome_watchdog.out.log"
    $err = Join-Path $root "data\upwork_chrome_watchdog.err.log"
    $pidFile = Join-Path $root "data\upwork_chrome_watchdog.pid"
    New-Item -ItemType Directory -Force -Path (Join-Path $root "data") | Out-Null
    $process = Start-Process -FilePath $python -ArgumentList @(
        $script,
        "--port", "$Port",
        "--profile-dir", $ProfileDir,
        "--pid-file", $pidFile
    ) -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline) {
        if (Test-WatchdogRunning) {
            Write-Host "Сторож памяти Upwork Chrome запущен: PID $(Get-Content -LiteralPath $pidFile)"
            return
        }
        if ($process.HasExited) {
            break
        }
        Start-Sleep -Milliseconds 300
    }
    $details = ""
    if (Test-Path -LiteralPath $err) {
        $details = (Get-Content -LiteralPath $err -ErrorAction SilentlyContinue) -join "`n"
    }
    throw "Сторож памяти Upwork Chrome не запустился.`n$details"
}

$needsStart = $Restart -or -not (Test-CdpReady) -or -not (Test-ProfileChromeHardened)
if ($needsStart) {
    if ($Restart -or (Get-ProfileChromePids).Count -gt 0) {
        Stop-ProfileChrome | Out-Null
    }
    Start-ProfileChrome
    if (-not (Wait-CdpReady)) {
        Stop-ProfileChrome | Out-Null
        Start-Sleep -Seconds 1
        Start-ProfileChrome
        if (-not (Wait-CdpReady)) {
            throw "Chrome не открыл CDP-порт $Port. Повторный запуск этого профиля тоже не открыл http://127.0.0.1:$Port/json/version."
        }
    }
}

if ($RestartWatchdog) {
    Stop-ChromeWatchdog | Out-Null
}

if (-not $SkipWatchdog) {
    Start-ChromeWatchdog
}

$global:LASTEXITCODE = 0
Write-Host "Chrome для Upwork запущен."
Write-Host "Профиль: $ProfileDir"
Write-Host "CDP на хосте: http://127.0.0.1:$Port"
Write-Host "Расширения выключены, память сторожит scripts\upwork_chrome_watchdog.py."
Write-Host "Войдите в Upwork в открытом окне."
Write-Host "Для контейнера укажите в .env адрес хоста, например:"
Write-Host "  UPWORK_CDP_URL=http://192.168.65.254:$Port"
