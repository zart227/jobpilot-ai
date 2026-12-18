# JobPilot AI — инструкции для агентов

Один разработчик, автоматизация фриланса: скрейп → фильтр → скоринг → отклик → одобрение в Telegram → отправка → чат → обучение.

Стек: Python 3.12, FastAPI, LangGraph, Celery, Redis, PostgreSQL (asyncpg), Qdrant, Playwright, aiogram. Настройки живут в `app/config.py` (`pydantic-settings`). Новые параметры читать оттуда, а не через разрозненный `os.environ`.

Cursor дополнительно подхватывает `.cursor/rules/`. Этот файл — общий контракт для всех агентов.

## Жёсткие ограничения

- Держать `PLATFORM_DRY_RUN=true`, пока оператор явно не принял live-отправку. Живые отклики и сообщения на Kwork, Upwork, FL.ru и Weblancer не отправлять.
- `sent` и `simulated_sent` — разные статусы. Dry-run фиксируется как симуляция. `confirmed_sent` ставить только после подтверждения площадки.
- Статусы job, proposal, Telegram pending и send attempt брать из `app/db/workflow_states.py` и `app/db/send_attempt_states.py`. Переходы — только разрешённые в `app/db/status_transitions.py`.
- Текст на площадку уходит после одобрения админа в Telegram. Карточки `telegram_pending` и `telegram_inbox_pending` остаются в цепочке.
- Сетевые data/control маршруты требуют `API_AUTH_TOKEN`. Флаг `API_AUTH_REQUIRED=false` сам по себе доступ не открывает (`app/api/auth.py`).
- Действия Telegram пропускать через `is_authorized_telegram`. В группе обязателен `TELEGRAM_ADMIN_USER_ID`.
- В логи писать id, статусы, коды ошибок и preview текста не длиннее 120 символов. Токены, cookies, storage state и полный текст откликов или переписки прогонять через `app/utils/log_scrubber.py`. Политика: `docs/ops-logging-policy.md`.
- Секреты и сессии остаются локальными: `.env`, `data/cursor_bridge.env`, `data/*session*`, Chrome-профили, signoff и `data/acceptance-evidence/`.
- Cursor bridge слушает `127.0.0.1`. Порт `19247` снаружи хоста не публиковать. См. `docs/cursor-bridge-security.md`.
- Интеграционные тесты: база с суффиксом `_test`, Redis DB ≥ 2 для `REDIS_URL`, `CELERY_BROKER_URL` и `CELERY_RESULT_BACKEND`, флаг `JOBPILOT_INTEGRATION_TESTS=1`. Рабочую базу `jobpilot_ai` и брокер DB 0/1 под тесты не подставлять.
- Браузерные тесты включаются `JOBPILOT_BROWSER_TESTS=1` и остаются на локальной фикстуре, без боевого storage state и `.env`.
- Рабочий `.env`, контейнеры, воркеры, бот и миграции рабочей базы трогать только по явной просьбе. Перед миграцией существующей базы — `scripts/migration_preflight.py`.

## Куда класть код

- Агенты: `app/agents/`. Пайплайн: `app/services/job_pipeline.py`.
- Отправка: `app/services/proposal_sender.py` и `*_browser.py`. Входящие: `app/services/*_inbox.py`, outbox — `app/services/notification_outbox.py`.
- LLM: `app/llm/`. Фильтр, обучение и сводки — `get_simple_llm_provider` (`ModelTask.SIMPLE`). Скоринг — `get_scoring_llm_provider`. Отклики, правки и ответы клиенту — `get_llm_provider` (`ModelTask.MAIN`).
- Новый скрейпер: наследник `BaseScraper`, регистрация в `app/scrapers/registry.py`, имя в `ENABLED_SCRAPERS`.
- Telegram: `app/telegram/`. Текст карточек — через `app/utils/telegram_markdown.py` (HTML), сырой Markdown модели в сообщение не класть.
- API: `app/main.py`. Celery: `app/tasks/`, расписание в `app/celery_app.py`.
- Схема: новая ревизия Alembic `YYYYMMDD_NNNN`, `down_revision` на текущий head. Уже применённые ревизии не переписывать. `upgrade` и `downgrade` проверяют колонки через inspector.

## Проверка

Из корня репозитория:

```powershell
python -m pytest -q
python -m ruff check app tests
```

Сначала запускать тесты затронутого модуля. `make verify` — когда меняется доставка, доступ или миграции. `make close-live` и любая live-отправка — только по отдельной явной просьбе оператора.

На Windows полный подъём: `.\scripts\start-jobpilot.ps1` (`WINDOWS-DEPLOY.md`). Upwork CDP в Docker Desktop ходит на IP хоста, не на `host.docker.internal`.

## Документы

`docs/runbook.md`, `docs/ops-logging-policy.md`, `docs/inbox-outbox-policy.md`, `docs/cursor-bridge-security.md`, `docs/kwork-live-acceptance.md`.
