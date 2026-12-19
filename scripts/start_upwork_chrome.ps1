param(
    [int]$Port = 9222,
    [string]$ProfileDir = "",
    [string]$Url = "https://www.upwork.com/ab/account-security/login"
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

function Get-ProfileChromePids {
    @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object {
        $_.CommandLine -and
        $_.CommandLine.Contains($ProfileDir) -and
        $_.CommandLine -notmatch "--type="
    } | Select-Object -ExpandProperty ProcessId)
}

function Stop-ProfileChrome {
    $pids = Get-ProfileChromePids
    if ($pids.Count -eq 0) {
        return $false
    }
    Write-Host "Закрываю Chrome с профилем Upwork: порт $Port не отвечает."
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

if (-not (Test-CdpReady)) {
    Stop-ProfileChrome | Out-Null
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

$global:LASTEXITCODE = 0
Write-Host "Chrome для Upwork запущен."
Write-Host "Профиль: $ProfileDir"
Write-Host "CDP на хосте: http://127.0.0.1:$Port"
Write-Host "Войдите в Upwork в открытом окне."
Write-Host "Для контейнера укажите в .env адрес хоста, например:"
Write-Host "  UPWORK_CDP_URL=http://192.168.65.254:$Port"
