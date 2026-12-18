param(
    [switch]$Build,
    [switch]$SkipTelegram,
    [switch]$SkipBridge,
    [switch]$SkipUpworkBrowser
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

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

function Ensure-DockerReady {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker CLI не найден в PATH."
    }
    & docker info --format "{{.ServerVersion}}" *> $null
    if ($LASTEXITCODE -eq 0) {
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
        & docker info --format "{{.ServerVersion}}" *> $null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "Docker engine готов."
            return
        }
    }
    throw "Docker Desktop не стал готов за 180 секунд."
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
Ensure-DockerReady

Write-Host "Запускаю Docker Compose..."
$composeArgs = @("compose", "-f", "docker-compose.windows.yml", "up", "-d")
if ($Build) {
    $composeArgs += "--build"
}
& docker @composeArgs
if ($LASTEXITCODE -ne 0) {
    throw "docker compose завершился с ошибкой."
}

Wait-ForApi -TimeoutSeconds 120
Write-Host "API готов: http://127.0.0.1:8010/health"

if (-not $SkipUpworkBrowser) {
    Write-Host "Проверяю браузер Upwork..."
    & (Join-Path $root "scripts\start_upwork_chrome.ps1")
}

if (-not $SkipBridge) {
    Write-Host "Проверяю Cursor bridge..."
    Start-CursorBridge
}

if (-not $SkipTelegram) {
    Write-Host "Запускаю Telegram-бота..."
    & docker compose -f docker-compose.windows.yml --profile telegram up -d telegram-bot
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось запустить telegram-bot."
    }
    & docker restart jobpilot-telegram | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось перезапустить telegram-bot."
    }
}

Write-Host ""
Write-Host "Готово."
Write-Host "API:            http://127.0.0.1:8010/health"
Write-Host "Контейнеры:"
& docker ps --format "  {{.Names}}`t{{.Status}}"
