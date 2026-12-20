param(
    [switch]$Build,
    [switch]$SkipTelegram,
    [switch]$SkipBridge,
    [switch]$SkipUpworkBrowser
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$composeFile = "docker-compose.windows.yml"
$appServices = @("api", "celery-worker", "celery-beat")
$dataServices = @("postgres", "redis", "qdrant")

function Test-TcpPort {
    param([int]$Port)
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $result = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $ok = $result.AsyncWaitHandle.WaitOne(300)
        if ($ok) {
            $client.EndConnect($result)
        }
        $client.Close()
        return $ok
    }
    catch {
        return $false
    }
}

function Wait-ForPort {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 30
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-TcpPort -Port $Port) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Wait-ForPortClosed {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 15
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-TcpPort -Port $Port)) {
            return $true
        }
        Start-Sleep -Milliseconds 300
    }
    return $false
}

function Wait-ForApi {
    param([int]$TimeoutSeconds = 120)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri "http://127.0.0.1:8010/health" `
                -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) {
                return
            }
        }
        catch {
        }
        Start-Sleep -Seconds 2
    }
    throw "API не ответил на http://127.0.0.1:8010/health за $TimeoutSeconds секунд."
}

function Test-DockerReady {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        return $false
    }
    & docker info --format "{{.ServerVersion}}" *> $null
    return $LASTEXITCODE -eq 0
}

function Ensure-DockerReady {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker CLI не найден в PATH."
    }
    if (Test-DockerReady) {
        return
    }

    $dockerDesktop = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (-not (Test-Path -LiteralPath $dockerDesktop)) {
        throw "Docker Desktop не найден: $dockerDesktop"
    }

    Write-Host "Docker Desktop не запущен — запускаю..."
    Start-Process -FilePath $dockerDesktop | Out-Null
    $deadline = (Get-Date).AddSeconds(180)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        if (Test-DockerReady) {
            Write-Host "Docker engine готов."
            return
        }
    }
    throw "Docker Desktop не стал готов за 180 секунд."
}

function Get-ComposeRunningServices {
    if (-not (Test-DockerReady)) {
        return @()
    }
    $output = & docker compose -f $composeFile --profile telegram ps --status running --services 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $output) {
        return @()
    }
    return @($output | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
}

function Test-ApiHealthy {
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:8010/health" `
            -UseBasicParsing -TimeoutSec 3
        return $response.StatusCode -eq 200
    }
    catch {
        return $false
    }
}

function Test-UpworkChromeRunning {
    if (Test-TcpPort -Port 9222) {
        return $true
    }
    $profileDir = Join-Path $root "data\upwork_chrome_profile"
    $processes = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -and
        $_.CommandLine.Contains($profileDir) -and
        $_.CommandLine -notmatch "--type="
    })
    return $processes.Count -gt 0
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

function Test-BridgeRunning {
    if (Test-TcpPort -Port 9247) {
        return $true
    }
    $pidFile = Join-Path $root "data\cursor_bridge.pid"
    if (-not (Test-Path -LiteralPath $pidFile)) {
        return $false
    }
    $bridgePid = (Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not $bridgePid) {
        return $false
    }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$bridgePid" -ErrorAction SilentlyContinue
    return [bool]($process -and $process.CommandLine -and $process.CommandLine.Contains("run_cursor_bridge.py"))
}

function Format-RunningLabel {
    param([bool]$Running)
    if ($Running) {
        return "запущен"
    }
    return "не запущен"
}

function Get-JobPilotRuntimeState {
    $composeRunning = @(Get-ComposeRunningServices)
    return [pscustomobject]@{
        DockerReady     = Test-DockerReady
        ComposeRunning  = $composeRunning
        ApiHealthy      = Test-ApiHealthy
        ChromeRunning   = Test-UpworkChromeRunning
        WatchdogRunning = Test-WatchdogRunning
        BridgeRunning   = Test-BridgeRunning
        TelegramRunning = $composeRunning -contains "telegram-bot"
    }
}

function Write-JobPilotRuntimeState {
    param($State)
    Write-Host "Проверяю, что уже запущено..."
    Write-Host ("  Docker:          {0}" -f (Format-RunningLabel $State.DockerReady))
    foreach ($service in ($dataServices + $appServices + @("telegram-bot"))) {
        $running = $State.ComposeRunning -contains $service
        Write-Host ("  {0,-16} {1}" -f ($service + ":"), (Format-RunningLabel $running))
    }
    Write-Host ("  API health:      {0}" -f $(if ($State.ApiHealthy) { "отвечает" } else { "нет ответа" }))
    Write-Host ("  Upwork Chrome:   {0}" -f (Format-RunningLabel $State.ChromeRunning))
    Write-Host ("  Сторож Chrome:   {0}" -f (Format-RunningLabel $State.WatchdogRunning))
    Write-Host ("  Cursor bridge:   {0}" -f (Format-RunningLabel $State.BridgeRunning))
}

function Restart-ComposeServices {
    param([string[]]$Services)
    $toRestart = @($Services | Where-Object { $_ })
    if ($toRestart.Count -eq 0) {
        return
    }
    Write-Host ("Перезапускаю уже запущенные контейнеры: {0}" -f ($toRestart -join ", "))
    & docker compose -f $composeFile --profile telegram restart @toRestart
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось перезапустить контейнеры: $($toRestart -join ', ')."
    }
}

function Ensure-BridgeEnvironment {
    $venvPython = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $venvPython)) {
        Write-Host "Создаю .venv для Cursor bridge..."
        $py = Get-Command py -ErrorAction SilentlyContinue
        if ($py) {
            & py -3.13 -m venv .venv
            if ($LASTEXITCODE -ne 0) {
                & python -m venv .venv
            }
        }
        else {
            & python -m venv .venv
        }
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
            throw "Не удалось создать .venv."
        }
    }

    & $venvPython -c "import cursor_sdk, dotenv" *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Устанавливаю зависимости Cursor bridge..."
        & $venvPython -m pip install --disable-pip-version-check `
            cursor-sdk==1.0.37 python-dotenv==1.2.4
        if ($LASTEXITCODE -ne 0) {
            throw "Не удалось установить зависимости Cursor bridge."
        }
    }
    return $venvPython
}

function Stop-CursorBridge {
    $pidFile = Join-Path $root "data\cursor_bridge.pid"
    $stopped = $false
    if (Test-Path -LiteralPath $pidFile) {
        $bridgePid = (Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($bridgePid) {
            $process = Get-CimInstance Win32_Process -Filter "ProcessId=$bridgePid" -ErrorAction SilentlyContinue
            if ($process -and $process.CommandLine -and $process.CommandLine.Contains("run_cursor_bridge.py")) {
                Write-Host "Останавливаю Cursor bridge."
                Stop-Process -Id ([int]$bridgePid) -Force -ErrorAction SilentlyContinue
                $stopped = $true
            }
        }
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    }
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -and $_.CommandLine.Contains("run_cursor_bridge.py")
    } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        $stopped = $true
    }
    if ($stopped -and -not (Wait-ForPortClosed -Port 9247 -TimeoutSeconds 15)) {
        throw "Cursor bridge не освободил порт 9247 после остановки."
    }
}

function Start-CursorBridge {
    if (Test-TcpPort -Port 9247) {
        Write-Host "Cursor bridge уже слушает 127.0.0.1:9247."
        return
    }

    $venvPython = Ensure-BridgeEnvironment
    $tmp = Join-Path $root "temp\cursor-bridge-tmp"
    $homeDir = Join-Path $root "temp\cursor-home"
    $stateDir = Join-Path $root "temp\cursor-bridge-state"
    New-Item -ItemType Directory -Force -Path $tmp, $homeDir, $stateDir | Out-Null

    $out = Join-Path $root "temp\cursor-bridge-detached.out.log"
    $err = Join-Path $root "temp\cursor-bridge-detached.err.log"
    Remove-Item -LiteralPath $out, $err -ErrorAction SilentlyContinue
    $pidFile = Join-Path $root "data\cursor_bridge.pid"
    if (Test-Path -LiteralPath $pidFile) {
        Remove-Item -LiteralPath $pidFile -Force
    }

    $envNames = @(
        "TEMP", "TMP", "TMPDIR", "USERPROFILE", "HOME",
        "CURSOR_DATA_DIR", "CURSOR_SDK_BRIDGE_STATE_ROOT"
    )
    $previous = @{}
    foreach ($name in $envNames) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
    }

    try {
        [Environment]::SetEnvironmentVariable("TEMP", $tmp, "Process")
        [Environment]::SetEnvironmentVariable("TMP", $tmp, "Process")
        [Environment]::SetEnvironmentVariable("TMPDIR", $tmp, "Process")
        [Environment]::SetEnvironmentVariable("USERPROFILE", $homeDir, "Process")
        [Environment]::SetEnvironmentVariable("HOME", $homeDir, "Process")
        [Environment]::SetEnvironmentVariable(
            "CURSOR_DATA_DIR", (Join-Path $homeDir ".cursor"), "Process"
        )
        [Environment]::SetEnvironmentVariable(
            "CURSOR_SDK_BRIDGE_STATE_ROOT", $stateDir, "Process"
        )

        $process = Start-Process -FilePath $venvPython -ArgumentList @(
            "scripts\run_cursor_bridge.py",
            "--workspace", "C:/Projects/jobpilot-ai",
            "--host", "127.0.0.1",
            "--port", "9247",
            "--public-port", "9247",
            "--force"
        ) -WorkingDirectory $root -WindowStyle Hidden `
            -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
    }
    finally {
        foreach ($name in $envNames) {
            $value = $previous[$name]
            if ($null -eq $value) {
                [Environment]::SetEnvironmentVariable($name, $null, "Process")
            }
            else {
                [Environment]::SetEnvironmentVariable($name, $value, "Process")
            }
        }
    }

    $ready = $false
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if ((Test-TcpPort -Port 9247) -and (Test-Path -LiteralPath $pidFile)) {
            $ready = $true
            break
        }
        if ($process.HasExited) {
            break
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) {
        $details = ""
        if (Test-Path -LiteralPath $err) {
            $details = (Get-Content -LiteralPath $err -ErrorAction SilentlyContinue) -join "`n"
        }
        throw "Cursor bridge не запустился.`n$details"
    }
    Write-Host "Cursor bridge запущен: PID $(Get-Content -LiteralPath $pidFile)"
}

if (-not (Test-Path -LiteralPath (Join-Path $root ".env"))) {
    throw "Файл .env не найден в $root"
}

Write-Host "JobPilot AI: запуск и настройка..."
$hostState = Get-JobPilotRuntimeState
Write-JobPilotRuntimeState -State $hostState

Ensure-DockerReady
$before = Get-JobPilotRuntimeState
if (-not $hostState.DockerReady) {
    Write-JobPilotRuntimeState -State $before
}

Write-Host "Запускаю Docker Compose..."
$composeArgs = @("compose", "-f", $composeFile, "up", "-d")
if ($Build) {
    $composeArgs += "--build"
}
& docker @composeArgs
if ($LASTEXITCODE -ne 0) {
    throw "docker compose завершился с ошибкой."
}

$runningApp = @($appServices | Where-Object { $before.ComposeRunning -contains $_ })
Restart-ComposeServices -Services $runningApp

Wait-ForApi -TimeoutSeconds 120
Write-Host "API готов: http://127.0.0.1:8010/health"

if (-not $SkipUpworkBrowser) {
    Write-Host "Проверяю браузер Upwork и сторож памяти..."
    $chromeScript = Join-Path $root "scripts\start_upwork_chrome.ps1"
    if ($before.ChromeRunning) {
        Write-Host "Upwork Chrome уже был запущен — перезапускаю."
        & $chromeScript -Restart
    }
    else {
        & $chromeScript
    }
    if ($before.WatchdogRunning) {
        Write-Host "Сторож памяти уже был запущен — перезапускаю."
        & $chromeScript -RestartWatchdog
    }
    elseif (-not (Test-WatchdogRunning)) {
        & $chromeScript
    }
    if (-not (Test-WatchdogRunning)) {
        throw "Сторож памяти Upwork Chrome не запущен."
    }
}

if (-not $SkipBridge) {
    Write-Host "Проверяю Cursor bridge..."
    if ($before.BridgeRunning) {
        Write-Host "Cursor bridge уже был запущен — перезапускаю."
        Stop-CursorBridge
    }
    Start-CursorBridge
}

if (-not $SkipTelegram) {
    Write-Host "Запускаю Telegram-бота..."
    & docker compose -f $composeFile --profile telegram up -d telegram-bot
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось запустить telegram-bot."
    }
    if ($before.TelegramRunning) {
        Write-Host "Telegram-бот уже был запущен — перезапускаю."
        & docker restart jobpilot-telegram | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Не удалось перезапустить telegram-bot."
        }
    }
}

Write-Host ""
Write-Host "Готово."
Write-Host "API:            http://127.0.0.1:8010/health"
Write-Host ("Сторож Chrome:  {0}" -f (Format-RunningLabel (Test-WatchdogRunning)))
Write-Host "Контейнеры:"
& docker ps --format "  {{.Names}}`t{{.Status}}"
