# Локальное развёртывание JobPilot AI на Windows

Проект развёрнут в `C:\Projects\jobpilot-ai` и запущен через Docker Desktop.

## Запуск и остановка

Один скрипт поднимает и настраивает весь стек: сначала проверяет, что уже
запущено, затем стартует недостающее и перезапускает уже работающие API,
Celery, Chrome для Upwork, сторож памяти, Cursor bridge и Telegram-бота.

```powershell
cd C:\Projects\jobpilot-ai
.\scripts\start-jobpilot.ps1
```

Если PowerShell блокирует выполнение `.ps1`:

```powershell
pwsh -ExecutionPolicy Bypass -File .\scripts\start-jobpilot.ps1
```

Полезные ключи: `-SkipTelegram`, `-SkipBridge`, `-SkipUpworkBrowser`, `-Build`.

Ручные команды (если нужен запуск по шагам):

```powershell
cd C:\Projects\jobpilot-ai

# Запуск (Docker Desktop должен быть запущен)
docker compose -f docker-compose.windows.yml up -d

# Остановка без удаления данных
docker compose -f docker-compose.windows.yml down

# Пересборка образа после изменения кода/зависимостей
docker compose -f docker-compose.windows.yml up -d --build
```

## Порты на хосте

Порты оригинального compose (8000, 6379, 5434, 6333/6334) заняты сервисами в WSL,
поэтому в Windows-варианте используются другие порты:

| Сервис   | Адрес на хосте                  |
| -------- | ------------------------------- |
| API      | http://127.0.0.1:8010           |
| Postgres | 127.0.0.1:55432                 |
| Redis    | 127.0.0.1:16379                 |
| Qdrant   | http://127.0.0.1:16333 (gRPC 16334) |

## Проверка

```powershell
curl.exe http://127.0.0.1:8010/health
curl.exe http://127.0.0.1:8010/ready
```

Маршруты данных требуют `API_AUTH_TOKEN` из `.env`:

```powershell
$token = ((Select-String -LiteralPath .env -Pattern '^API_AUTH_TOKEN=').Line -split '=', 2)[1]
curl.exe -H "Authorization: Bearer $token" http://127.0.0.1:8010/stats
```

## Что настроено сейчас

- Postgres, Redis, Qdrant, API, Celery worker и Celery beat запущены.
- Миграции Alembic применены при старте API.
- `PLATFORM_DRY_RUN=true` — реальная отправка откликов на площадки выключена.
- `PROXY_ENABLED=false`, `OPENAI_PROXY_LIST`/`TELEGRAM_PROXY_LIST` очищены.
- `ENABLED_SCRAPERS=upwork,kwork` — скрейпинг Upwork/Kwork включён.
- `TELEGRAM_DEV_AGENT_ENABLED=true` — dev-агент включён, Cursor bridge запускается на хосте.
- Telegram-бот не входит в профиль по умолчанию.

## Dev-агент (Telegram → Cursor)

Bridge работает на Windows-хосте и подключается к Telegram-боту в Docker.

```powershell
$tmp = 'C:\Projects\jobpilot-ai\temp\cursor-bridge-tmp'
$homeDir = 'C:\Projects\jobpilot-ai\temp\cursor-home'
New-Item -ItemType Directory -Force -Path $tmp, $homeDir | Out-Null
$env:TEMP = $tmp; $env:TMP = $tmp; $env:TMPDIR = $tmp
$env:USERPROFILE = $homeDir; $env:HOME = $homeDir
$env:CURSOR_DATA_DIR = Join-Path $homeDir '.cursor'
$env:CURSOR_SDK_BRIDGE_STATE_ROOT = 'C:\Projects\jobpilot-ai\temp\cursor-bridge-state'
.\.venv\Scripts\python.exe scripts\run_cursor_bridge.py `
  --workspace C:/Projects/jobpilot-ai `
  --host 127.0.0.1 --port 9247 --public-port 9247 --force
```

`USERPROFILE`/`HOME` указывают на каталог внутри проекта, чтобы Cursor SDK хранил
`sdk-agent-store` в `temp/cursor-home/.cursor` и не зависел от прав на профиль пользователя.

После запуска bridge создаёт `data/cursor_bridge.env`. Telegram-бот читает его из
смонтированного каталога `data`; после изменения `.env` или bridge перезапустите бота:

```powershell
docker restart jobpilot-telegram
```

В логах бота (`docker logs --tail 20 jobpilot-telegram`) должно быть
`Dev agent enabled` и workspace `C:\Projects\jobpilot-ai`.

## Upwork: видимый Chrome через CDP

Для отправки откликов и чтения чатов Upwork приложение подключается к уже
запущенному Chrome по CDP. Без браузера задачи Upwork завершаются ошибкой
`connect ECONNREFUSED ...:9222`.

Запуск браузера с отдельным профилем:

```powershell
.\scripts\start_upwork_chrome.ps1
```

Скрипт откроет Chrome с профилем `data\upwork_chrome_profile` и CDP-портом `9222`.
Расширения в этом окне выключены, число renderer-процессов ограничено, кэш уменьшен.
После запуска поднимается сторож `scripts\upwork_chrome_watchdog.py`: он смотрит
только этот профиль, в простое закрывает лишние вкладки и перезапускает Chrome,
если память или CPU держатся выше порога. Пока JobPilot держит CDP-lock, сторож
только пишет расход в `data\upwork_chrome_watchdog.log`.
`.\scripts\start-jobpilot.ps1` тоже запускает этот сторож и перезапускает его,
если процесс уже был жив.
Войдите в Upwork в открытом окне. Если окно уже было открыто с этим профилем без
CDP-порта или без ограничивающих флагов, скрипт перезапустит именно этот Chrome.

В `.env` для Docker Desktop Windows укажите IP хоста, на который резолвится
`host.docker.internal`:

```env
UPWORK_CDP_URL=http://192.168.65.254:9222
```

Проверить IP из контейнера:

```powershell
docker exec jobpilot-celery-worker python -c "import socket; print(socket.gethostbyname('host.docker.internal'))"
```

После запуска Chrome перезапустите сервисы, чтобы они подхватили настройку:

```powershell
docker compose -f docker-compose.windows.yml restart api celery-worker celery-beat telegram-bot
```

Проверка CDP из контейнера:

```powershell
docker exec jobpilot-celery-worker python -c "import urllib.request; print(urllib.request.urlopen('http://192.168.65.254:9222/json/version', timeout=5).status)"
```

Ожидаемый ответ — `200`.

## Что заполнить для полноценной работы

В `.env` задайте реальные значения:

- `OPENAI_API_KEY` — ключ OpenAI (уже присутствует в локальном `.env`).
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID`, `TELEGRAM_ADMIN_USER_ID`.
- `OLLAMA_API_KEY` (или переключите `LLM_SIMPLE_PROVIDER=openai`).
- При необходимости `KWORK_EMAIL`, `KWORK_PASSWORD`.
- `ENABLED_SCRAPERS`, например `generic,kwork` или `kwork`.

После запуска Telegram-бота:

```powershell
docker compose -f docker-compose.windows.yml --profile telegram up -d telegram-bot
```

## Особенности этой машины

Docker daemon не может скачивать образы напрямую: Kaspersky подменяет TLS-сертификаты,
и Go-клиент Docker отклоняет их (`duplicate extension OID 2.5.29.35`). Образы
(`python:3.12-slim`, `postgres:16-alpine`, `redis:7-alpine`, `qdrant/qdrant:v1.13.6`)
были загружены через `scripts/windows_pull_image.py` из `mirror.gcr.io` и `docker load`.

Корпоративный корневой сертификат Kaspersky добавлен в `docker/ca/kaspersky-root.crt`
и встраивается в образ `Dockerfile.windows`, чтобы контейнеры могли ходить в HTTPS.
Файл `docker-compose.windows.yml` и `Dockerfile.windows` — локальные адаптации под Windows.
