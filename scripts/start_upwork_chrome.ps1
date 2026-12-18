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

function Test-CdpPort {
    (Test-NetConnection -ComputerName 127.0.0.1 -Port $Port -WarningAction SilentlyContinue).TcpTestSucceeded
}

if (-not (Test-CdpPort)) {
    $arguments = @(
        "--user-data-dir=$ProfileDir",
        "--remote-debugging-port=$Port",
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        $Url
    )
    Start-Process -FilePath $chrome -ArgumentList $arguments | Out-Null

    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-CdpPort) {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        throw "Chrome не открыл CDP-порт $Port. Если окно с этим профилем уже открыто, закройте его и повторите запуск."
    }
}

Write-Host "Chrome для Upwork запущен."
Write-Host "Профиль: $ProfileDir"
Write-Host "CDP на хосте: http://127.0.0.1:$Port"
Write-Host "Войдите в Upwork в открытом окне."
Write-Host "Для контейнера укажите в .env адрес хоста, например:"
Write-Host "  UPWORK_CDP_URL=http://192.168.65.254:$Port"
