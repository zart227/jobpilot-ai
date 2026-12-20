import json
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = Field(default="JobPilot AI", alias="APP_NAME")
    app_env: str = Field(default="development", alias="APP_ENV")
    debug: bool = Field(default=False, alias="DEBUG")
    sqlalchemy_echo: bool = Field(
        default=False,
        alias="SQLALCHEMY_ECHO",
        description="Log SQL statements (local debugging only; never enable in production)",
    )
    platform_dry_run: bool = Field(
        default=False,
        alias="PLATFORM_DRY_RUN",
        description="Skip real Kwork/Telegram platform API calls; still records send_attempts and DB state",
    )
    api_host: str = Field(default="0.0.0.0", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    api_auth_token: str = Field(
        default="",
        alias="API_AUTH_TOKEN",
        description="Bearer or X-API-Key token; required for network access",
    )
    api_auth_required: bool = Field(default=True, alias="API_AUTH_REQUIRED")
    api_allow_unauthenticated_local: bool = Field(
        default=False, alias="API_ALLOW_UNAUTHENTICATED_LOCAL",
        description="Opt-in dev-only bypass: literal loopback bind and loopback peer required",
    )
    api_list_limit_max: int = Field(default=200, ge=1, le=1000, alias="API_LIST_LIMIT_MAX")
    api_rate_limit_enabled: bool = Field(default=True, alias="API_RATE_LIMIT_ENABLED")
    api_rate_limit_requests: int = Field(
        default=120,
        ge=1,
        le=10_000,
        alias="API_RATE_LIMIT_REQUESTS",
        description="Max authenticated/anonymous API requests per client per window",
    )
    api_rate_limit_window_seconds: int = Field(
        default=60,
        ge=1,
        le=3600,
        alias="API_RATE_LIMIT_WINDOW_SECONDS",
    )
    api_rate_limit_fail_open: bool = Field(
        default=False,
        alias="API_RATE_LIMIT_FAIL_OPEN",
        description="If Redis is down, allow traffic (false = 503)",
    )

    database_url: str = Field(
        default="postgresql+asyncpg://jobpilot:jobpilot_secret@localhost:5432/jobpilot_ai",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    celery_broker_url: str = Field(default="redis://localhost:6379/0", alias="CELERY_BROKER_URL")
    celery_result_backend: str = Field(
        default="redis://localhost:6379/1", alias="CELERY_RESULT_BACKEND"
    )

    qdrant_url: str = Field(default="http://localhost:6333", alias="QDRANT_URL")
    qdrant_collection_prefix: str = Field(
        default="jobpilot_ai", alias="QDRANT_COLLECTION_PREFIX"
    )

    llm_provider: Literal["openai", "anthropic", "cursor", "openrouter", "gemini", "groq", "sambanova", "cohere"] = Field(
        default="openai", alias="LLM_PROVIDER"
    )
    llm_simple_provider: Literal[
        "ollama", "openai", "anthropic", "cursor", "openrouter", "gemini", "groq", "sambanova", "cohere", "same"
    ] = Field(
        default="ollama",
        alias="LLM_SIMPLE_PROVIDER",
        description="Provider for filter/learning/summaries; scoring uses OLLAMA_SCORING_MODEL; proposals and chats use LLM_PROVIDER",
    )
    ollama_base_url: str = Field(
        default="https://ollama.com",
        alias="OLLAMA_BASE_URL",
    )
    ollama_api_key: str = Field(
        default="",
        alias="OLLAMA_API_KEY",
        description="Ollama Cloud API key (ollama.com/settings/keys); optional for local ollama signin",
    )
    ollama_model: str = Field(default="nemotron-3-nano:30b", alias="OLLAMA_MODEL")
    ollama_scoring_model: str = Field(default="gpt-oss:120b", alias="OLLAMA_SCORING_MODEL")
    ollama_timeout_seconds: float = Field(default=120.0, alias="OLLAMA_TIMEOUT_SECONDS")
    ollama_session_cookie: str = Field(
        default="",
        alias="OLLAMA_SESSION_COOKIE",
        description="Browser __Secure-session cookie for ollama.com/settings usage scrape",
    )
    ollama_aid: str = Field(
        default="",
        alias="OLLAMA_AID",
        description="Browser aid cookie for ollama.com/settings usage scrape",
    )
    ollama_cf_clearance: str = Field(
        default="",
        alias="OLLAMA_CF_CLEARANCE",
        description="Optional Cloudflare cf_clearance cookie for settings scrape",
    )
    ollama_usage_warn_percent: float = Field(default=85.0, alias="OLLAMA_USAGE_WARN_PERCENT")
    ollama_usage_critical_percent: float = Field(default=95.0, alias="OLLAMA_USAGE_CRITICAL_PERCENT")
    ollama_usage_cache_seconds: int = Field(default=60, alias="OLLAMA_USAGE_CACHE_SECONDS")
    ollama_usage_alert_cooldown_seconds: int = Field(
        default=3600,
        alias="OLLAMA_USAGE_ALERT_COOLDOWN_SECONDS",
    )
    ollama_auto_fallback: bool = Field(
        default=True,
        alias="OLLAMA_AUTO_FALLBACK",
        description="Fall back to OPENAI_SIMPLE_MODEL for simple LLM when Ollama limits are critical",
    )
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    openrouter_model: str = Field(default="openrouter/free", alias="OPENROUTER_MODEL")
    openrouter_simple_model: str = Field(default="openrouter/free", alias="OPENROUTER_SIMPLE_MODEL")
    openrouter_timeout_seconds: float = Field(default=120.0, gt=0, alias="OPENROUTER_TIMEOUT_SECONDS")
    openrouter_fallback_to_ollama: bool = Field(default=False, alias="OPENROUTER_FALLBACK_TO_OLLAMA")
    openrouter_fallback_to_gemini: bool = Field(default=True, alias="OPENROUTER_FALLBACK_TO_GEMINI")
    openrouter_proxy_list: str = Field(default="", alias="OPENROUTER_PROXY_LIST")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.8-flash", alias="GEMINI_MODEL")
    gemini_simple_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_SIMPLE_MODEL")
    gemini_timeout_seconds: float = Field(default=60.0, gt=0, alias="GEMINI_TIMEOUT_SECONDS")
    groq_api_key: str = Field(default="", alias="GROQ_API_KEY")
    groq_model: str = Field(default="openai/gpt-oss-120b", alias="GROQ_MODEL")
    groq_simple_model: str = Field(default="openai/gpt-oss-20b", alias="GROQ_SIMPLE_MODEL")
    groq_timeout_seconds: float = Field(default=60.0, gt=0, alias="GROQ_TIMEOUT_SECONDS")
    openrouter_fallback_to_groq: bool = Field(default=True, alias="OPENROUTER_FALLBACK_TO_GROQ")
    sambanova_api_key: str = Field(default="", alias="SAMBANOVA_API_KEY")
    sambanova_model: str = Field(default="gpt-oss-120b", alias="SAMBANOVA_MODEL")
    sambanova_simple_model: str = Field(default="gemma-4-31B-it", alias="SAMBANOVA_SIMPLE_MODEL")
    sambanova_timeout_seconds: float = Field(default=60.0, gt=0, alias="SAMBANOVA_TIMEOUT_SECONDS")
    openrouter_fallback_to_sambanova: bool = Field(default=True, alias="OPENROUTER_FALLBACK_TO_SAMBANOVA")
    cohere_api_key: str = Field(default="", alias="COHERE_API_KEY")
    cohere_model: str = Field(default="command-a-plus-05-2026", alias="COHERE_MODEL")
    cohere_simple_model: str = Field(default="command-r7b-12-2024", alias="COHERE_SIMPLE_MODEL")
    cohere_timeout_seconds: float = Field(default=60.0, gt=0, alias="COHERE_TIMEOUT_SECONDS")
    openrouter_fallback_to_cohere: bool = Field(default=True, alias="OPENROUTER_FALLBACK_TO_COHERE")
    openrouter_models_cache_seconds: int = Field(
        default=300,
        ge=30,
        alias="OPENROUTER_MODELS_CACHE_SECONDS",
        description="TTL for cached OpenRouter /models list used by auto selection",
    )
    openrouter_auto_prefer: str = Field(
        default="",
        alias="OPENROUTER_AUTO_PREFER",
        description="Comma-separated model id prefixes preferred for auto free selection (main)",
    )
    openrouter_simple_auto_prefer: str = Field(
        default="",
        alias="OPENROUTER_SIMPLE_AUTO_PREFER",
        description="Preferred prefixes for simple-task auto free selection",
    )
    ollama_models_cache_seconds: int = Field(
        default=300,
        ge=30,
        alias="OLLAMA_MODELS_CACHE_SECONDS",
        description="TTL for cached Ollama /api/tags list used by auto selection",
    )
    ollama_auto_prefer: str = Field(
        default="",
        alias="OLLAMA_AUTO_PREFER",
        description="Comma-separated installed model names preferred for OLLAMA_MODEL=auto",
    )
    ollama_scoring_auto_prefer: str = Field(
        default="",
        alias="OLLAMA_SCORING_AUTO_PREFER",
        description="Preferred installed models for OLLAMA_SCORING_MODEL=auto",
    )
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")
    openai_simple_model: str = Field(
        default="gpt-4o-mini",
        alias="OPENAI_SIMPLE_MODEL",
        description="Cheap OpenAI model for filter/score/chat and Ollama auto-fallback",
    )
    openai_timeout_seconds: float = Field(default=30.0, alias="OPENAI_TIMEOUT_SECONDS")
    openai_max_retries: int = Field(default=3, alias="OPENAI_MAX_RETRIES")
    openai_admin_api_key: str = Field(
        default="",
        alias="OPENAI_ADMIN_API_KEY",
        description="Admin API key for organization/costs spend tracking",
    )
    openai_session_token: str = Field(
        default="",
        alias="OPENAI_SESSION_TOKEN",
        description="Browser session Bearer token for billing/credit_grants (platform.openai.com)",
    )
    openai_session_cookie: str = Field(
        default="",
        alias="OPENAI_SESSION_COOKIE",
        description="Optional browser Cookie header (used together with OPENAI_SESSION_TOKEN)",
    )
    openai_budget_usd: float = Field(
        default=0.0,
        alias="OPENAI_BUDGET_USD",
        description="Manual prepaid balance for estimated remaining when credits API unavailable",
    )
    openai_balance_warn_usd: float = Field(default=5.0, alias="OPENAI_BALANCE_WARN_USD")
    openai_balance_critical_usd: float = Field(default=2.0, alias="OPENAI_BALANCE_CRITICAL_USD")
    openai_usage_cache_seconds: int = Field(default=300, alias="OPENAI_USAGE_CACHE_SECONDS")
    openai_usage_alert_cooldown_seconds: int = Field(
        default=3600,
        alias="OPENAI_USAGE_ALERT_COOLDOWN_SECONDS",
    )
    openai_cost_lookback_days: int = Field(default=30, alias="OPENAI_COST_LOOKBACK_DAYS")
    proxy: str = Field(
        default="",
        alias="PROXY",
        description="Single proxy for all services (HTTP/SOCKS5), e.g. v2raytun local port",
    )
    proxy_enabled: bool = Field(
        default=True,
        alias="PROXY_ENABLED",
        description="Master switch: false = direct connection, no proxy lists",
    )
    openai_proxy_list: str = Field(
        default="",
        alias="OPENAI_PROXY_LIST",
        description="Path to proxy list for OpenAI (e.g. Poland residential)",
    )
    ollama_proxy_list: str = Field(
        default="",
        alias="OLLAMA_PROXY_LIST",
        description="Path to proxy list for Ollama Cloud; falls back to OPENAI_PROXY_LIST",
    )
    telegram_proxy_list: str = Field(
        default="",
        alias="TELEGRAM_PROXY_LIST",
        description="Path to proxy list for Telegram bot",
    )
    proxy_rotate: bool = Field(default=True, alias="PROXY_ROTATE")
    proxy_rotate_mode: str = Field(default="sequential", alias="PROXY_ROTATE_MODE")
    proxy_max_attempts: int = Field(default=5, alias="PROXY_MAX_ATTEMPTS")
    proxy_state_dir: str = Field(default="./data", alias="PROXY_STATE_DIR")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    anthropic_model: str = Field(default="claude-3-5-haiku-latest", alias="ANTHROPIC_MODEL")
    cursor_api_key: str = Field(default="", alias="CURSOR_API_KEY")
    cursor_model: str = Field(default="composer-2.5", alias="CURSOR_MODEL")
    cursor_workspace: str = Field(default=".", alias="CURSOR_WORKSPACE")
    cursor_workspace_host: str = Field(
        default="",
        alias="CURSOR_WORKSPACE_HOST",
        description="Host path to project for Cursor agent (required in Docker)",
    )
    cursor_bridge_port: int = Field(default=9247, alias="CURSOR_BRIDGE_PORT")
    jobpilot_in_docker: bool = Field(default=False, alias="JOBPILOT_IN_DOCKER")
    cursor_agent_timeout_seconds: float = Field(
        default=600.0,
        alias="CURSOR_AGENT_TIMEOUT_SECONDS",
        description="Timeout for dev-agent runs via Cursor SDK bridge",
    )
    cursor_bridge_base_url: str = Field(
        default="",
        alias="CURSOR_BRIDGE_BASE_URL",
        description="External bridge URL when bot runs in Docker (from run_cursor_bridge.py)",
    )
    cursor_bridge_auth_token: str = Field(
        default="",
        alias="CURSOR_BRIDGE_AUTH_TOKEN",
        description="Auth token printed by run_cursor_bridge.py",
    )
    telegram_dev_agent_enabled: bool = Field(
        default=True,
        alias="TELEGRAM_DEV_AGENT_ENABLED",
        description="Allow /dev commands to talk to local Cursor agent",
    )
    dev_agent_log_enabled: bool = Field(
        default=True,
        alias="DEV_AGENT_LOG_ENABLED",
        description="Write dev-agent request/response audit logs to data/dev_agent_logs",
    )
    dev_agent_log_dir: str = Field(
        default="data/dev_agent_logs",
        alias="DEV_AGENT_LOG_DIR",
    )

    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    telegram_admin_chat_id: str = Field(default="", alias="TELEGRAM_ADMIN_CHAT_ID")
    telegram_admin_user_id: str = Field(
        default="",
        alias="TELEGRAM_ADMIN_USER_ID",
        description="Telegram user id allowed to approve/send (recommended in production)",
    )
    telegram_register_commands: bool = Field(
        default=True,
        alias="TELEGRAM_REGISTER_COMMANDS",
        description="Set false if setMyCommands hangs behind proxy; bot still polls",
    )

    developer_name: str = Field(default="Developer", alias="DEVELOPER_NAME")
    upwork_developer_name: str = Field(
        default="",
        alias="UPWORK_DEVELOPER_NAME",
        description="Display name for Upwork proposals; falls back to DEVELOPER_NAME when empty",
    )
    upwork_developer_skills: str = Field(default="", alias="UPWORK_DEVELOPER_SKILLS")
    upwork_developer_hourly_rate: float | None = Field(
        default=None,
        alias="UPWORK_DEVELOPER_HOURLY_RATE",
        description="Upwork hourly rate; falls back to DEVELOPER_HOURLY_RATE when empty",
    )
    upwork_developer_bio: str = Field(default="", alias="UPWORK_DEVELOPER_BIO")
    developer_skills: str = Field(
        default="Python,FastAPI,PostgreSQL,Docker", alias="DEVELOPER_SKILLS"
    )
    developer_hourly_rate: float = Field(default=50.0, alias="DEVELOPER_HOURLY_RATE")
    developer_bio: str = Field(
        default="Experienced freelance developer.", alias="DEVELOPER_BIO"
    )
    developer_portfolio: str = Field(
        default="",
        alias="DEVELOPER_PORTFOLIO",
        description="Relevant projects for Kwork offers: name, stack, link per line",
    )
    developer_excluded_skills: str = Field(
        default="n8n", alias="DEVELOPER_EXCLUDED_SKILLS"
    )

    review_first_mode: bool = Field(default=True, alias="REVIEW_FIRST_MODE")
    review_max_hours: float = Field(default=8.0, gt=0, alias="REVIEW_MAX_HOURS")
    review_max_calendar_days: float = Field(
        default=7.0, gt=0, alias="REVIEW_MAX_CALENDAR_DAYS"
    )
    client_min_rating: float = Field(default=4.8, ge=0, le=5, alias="CLIENT_MIN_RATING")
    client_min_paid_orders: int = Field(default=1, ge=1, alias="CLIENT_MIN_PAID_ORDERS")
    upwork_client_min_total_spent: float = Field(
        default=50.0,
        ge=0,
        alias="UPWORK_CLIENT_MIN_TOTAL_SPENT",
        description="Minimum total spend for Upwork clients before applying",
    )
    upwork_client_min_hire_percent: float = Field(
        default=50.0,
        ge=0,
        le=100,
        alias="UPWORK_CLIENT_MIN_HIRE_PERCENT",
        description="Minimum Upwork client hire rate before applying",
    )
    upwork_developer_talent_type: str = Field(
        default="independent",
        alias="UPWORK_DEVELOPER_TALENT_TYPE",
        description="Freelancer talent type used against Upwork preferred qualifications",
    )
    upwork_developer_job_success: float | None = Field(
        default=None,
        alias="UPWORK_DEVELOPER_JOB_SUCCESS",
        description="Known Upwork Job Success Score; empty skips JSS mismatch checks",
    )
    upwork_developer_hours_billed: float | None = Field(
        default=None,
        alias="UPWORK_DEVELOPER_HOURS_BILLED",
        description="Known Upwork hours billed; empty skips hours mismatch checks",
    )
    upwork_developer_earnings_usd: float | None = Field(
        default=None,
        alias="UPWORK_DEVELOPER_EARNINGS_USD",
        description="Known Upwork earnings in USD; empty skips earnings mismatch checks",
    )
    upwork_developer_english: str = Field(
        default="",
        alias="UPWORK_DEVELOPER_ENGLISH",
        description="Known Upwork English level; empty skips English mismatch checks",
    )
    upwork_developer_location: str = Field(
        default="",
        alias="UPWORK_DEVELOPER_LOCATION",
        description="Known Upwork freelancer location; empty skips location mismatch checks",
    )

    scrape_interval_minutes: int = Field(default=30, alias="SCRAPE_INTERVAL_MINUTES")
    enabled_scrapers: str = Field(default="generic,kwork", alias="ENABLED_SCRAPERS")
    generic_scraper_url: str = Field(
        default="https://example-freelance.com/jobs", alias="GENERIC_SCRAPER_URL"
    )
    generic_scraper_selectors: str = Field(default="{}", alias="GENERIC_SCRAPER_SELECTORS")

    fl_ru_listing_url: str = Field(
        default="https://www.fl.ru/projects/?kind=1",
        alias="FL_RU_LISTING_URL",
        description="FL.ru feed URL when FL_RU_LISTING_URLS is empty",
    )
    fl_ru_listing_urls: str = Field(
        default="",
        alias="FL_RU_LISTING_URLS",
        description="Comma-separated FL.ru category/search URLs (orders: ?kind=1)",
    )
    fl_ru_max_pages: int = Field(
        default=3,
        ge=1,
        le=30,
        alias="FL_RU_MAX_PAGES",
        description="Pages per listing URL (?page=N appended when N>1)",
    )
    fl_ru_fetch_details: bool = Field(
        default=True,
        alias="FL_RU_FETCH_DETAILS",
        description="Load project page for full description when listing text is truncated",
    )
    fl_ru_simple_orders_only: bool = Field(
        default=True,
        alias="FL_RU_SIMPLE_ORDERS_ONLY",
        description="Scrape heuristics + filter: only small bounded dev tasks (like review-first)",
    )
    fl_ru_max_budget_rub: float = Field(
        default=100_000.0,
        ge=0,
        alias="FL_RU_MAX_BUDGET_RUB",
        description="Skip FL.ru jobs whose budget_max exceeds this (0 = disable)",
    )
    fl_ru_free_offers_only: bool = Field(
        default=True,
        alias="FL_RU_FREE_OFFERS_ONLY",
        description="Only scrape FL.ru projects with the «Для всех» badge (free response, no paid pack)",
    )
    fl_ru_email: str = Field(default="", alias="FL_RU_EMAIL")
    fl_ru_password: str = Field(default="", alias="FL_RU_PASSWORD")
    fl_ru_storage_state: str = Field(
        default="",
        alias="FL_RU_STORAGE_STATE",
        description="Playwright storage state JSON after manual FL.ru login",
    )
    fl_ru_scrape_login: bool = Field(
        default=False,
        alias="FL_RU_SCRAPE_LOGIN",
        description="If true and no valid session file, log in with FL_RU_EMAIL/PASSWORD before scrape",
    )

    weblancer_listing_url: str = Field(
        default="https://www.weblancer.net/freelance/veb-programmirovanie-31/",
        alias="WEBLANCER_LISTING_URL",
    )
    weblancer_listing_urls: str = Field(
        default="",
        alias="WEBLANCER_LISTING_URLS",
        description="Comma-separated category URLs (overrides WEBLANCER_LISTING_URL)",
    )
    weblancer_max_pages: int = Field(default=2, ge=1, alias="WEBLANCER_MAX_PAGES")
    weblancer_fetch_details: bool = Field(default=True, alias="WEBLANCER_FETCH_DETAILS")
    weblancer_simple_orders_only: bool = Field(
        default=True,
        alias="WEBLANCER_SIMPLE_ORDERS_ONLY",
    )
    weblancer_max_budget_rub: float = Field(
        default=100_000.0,
        ge=0,
        alias="WEBLANCER_MAX_BUDGET_RUB",
    )
    weblancer_storage_state: str = Field(
        default="",
        alias="WEBLANCER_STORAGE_STATE",
        description="Playwright storage state after manual login (Cloudflare bypass)",
    )
    weblancer_email: str = Field(default="", alias="WEBLANCER_EMAIL")
    weblancer_password: str = Field(default="", alias="WEBLANCER_PASSWORD")
    weblancer_scrape_login: bool = Field(
        default=False,
        alias="WEBLANCER_SCRAPE_LOGIN",
        description="If true and no valid session file, log in with WEBLANCER_EMAIL/PASSWORD before scrape",
    )
    weblancer_scrape_transport: Literal["auto", "http", "playwright", "chrome", "flaresolverr"] = Field(
        default="auto",
        alias="WEBLANCER_SCRAPE_TRANSPORT",
        description="auto tries http → chrome → playwright → flaresolverr",
    )
    weblancer_flaresolverr_url: str = Field(
        default="",
        alias="WEBLANCER_FLARESOLVERR_URL",
        description="Base URL e.g. http://127.0.0.1:8191 when using FlareSolverr",
    )

    upwork_email: str = Field(default="", alias="UPWORK_EMAIL")
    upwork_password: str = Field(default="", alias="UPWORK_PASSWORD")
    upwork_storage_state: str = Field(
        default="",
        alias="UPWORK_STORAGE_STATE",
        description="Playwright storage state JSON with Upwork cookies",
    )
    upwork_cdp_url: str = Field(
        default="",
        alias="UPWORK_CDP_URL",
        description="Optional Chrome DevTools URL for a logged-in visible Chrome",
    )
    upwork_chrome_memory_warn_mb: int = Field(
        default=1536,
        ge=256,
        alias="UPWORK_CHROME_MEMORY_WARN_MB",
        description="Log a warning when the dedicated Upwork Chrome exceeds this working set",
    )
    upwork_chrome_memory_limit_mb: int = Field(
        default=2560,
        ge=512,
        alias="UPWORK_CHROME_MEMORY_LIMIT_MB",
        description="Restart the dedicated Upwork Chrome when idle memory stays above this",
    )
    upwork_chrome_max_idle_tabs: int = Field(
        default=1,
        ge=1,
        le=4,
        alias="UPWORK_CHROME_MAX_IDLE_TABS",
        description="Keep at most this many page tabs while the Upwork CDP lock is free",
    )
    upwork_chrome_cpu_limit_percent: int = Field(
        default=70,
        ge=10,
        le=100,
        alias="UPWORK_CHROME_CPU_LIMIT_PERCENT",
        description="Restart idle Upwork Chrome after sustained CPU above this share of the host",
    )
    upwork_chrome_watchdog_interval_seconds: int = Field(
        default=20,
        ge=5,
        alias="UPWORK_CHROME_WATCHDOG_INTERVAL_SECONDS",
        description="How often the host watchdog samples the dedicated Upwork Chrome",
    )
    upwork_chrome_restart_cooldown_seconds: int = Field(
        default=300,
        ge=30,
        alias="UPWORK_CHROME_RESTART_COOLDOWN_SECONDS",
        description="Minimum pause between automatic Upwork Chrome restarts",
    )
    upwork_search_url: str = Field(
        default="https://www.upwork.com/nx/search/jobs/",
        alias="UPWORK_SEARCH_URL",
        description="Upwork job search URL used by the scraper",
    )
    upwork_search_urls: str = Field(
        default="",
        alias="UPWORK_SEARCH_URLS",
        description="Comma-separated Upwork search URLs for a broader stack",
    )
    upwork_scrape_login: bool = Field(
        default=True,
        alias="UPWORK_SCRAPE_LOGIN",
        description="Log in via browser before scraping Upwork when no saved session exists",
    )

    kwork_email: str = Field(default="", alias="KWORK_EMAIL")
    kwork_password: str = Field(default="", alias="KWORK_PASSWORD")
    kwork_category_url: str = Field(
        default="https://kwork.ru/projects?a=1", alias="KWORK_CATEGORY_URL"
    )
    kwork_skip_portfolio_jobs: bool = Field(
        default=True,
        alias="KWORK_SKIP_PORTFOLIO_JOBS",
        description="Skip Kwork jobs that require portfolio kworks (sites/SaaS/apps)",
    )
    kwork_max_pages: int = Field(default=5, alias="KWORK_MAX_PAGES")
    kwork_scrape_login: bool = Field(
        default=False,
        alias="KWORK_SCRAPE_LOGIN",
        description="Login before scraping (skewed listing); keep false for public category feed",
    )
    kwork_storage_state: str = Field(default="", alias="KWORK_STORAGE_STATE")
    kwork_offer_discount_percent: float = Field(
        default=20.0,
        alias="KWORK_OFFER_DISCOUNT_PERCENT",
        description="Bid this % below buyer desired budget (competitive pricing)",
    )
    kwork_default_payment_type_label: str = Field(
        default="Безопасная",
        alias="KWORK_DEFAULT_PAYMENT_TYPE_LABEL",
        description="Partial label for Kwork payment type on new_offer (must match UI option)",
    )
    kwork_pause_enabled: bool = Field(
        default=True,
        alias="KWORK_PAUSE_ENABLED",
        description="Pause Kwork scrape, LLM pipeline and proposal delivery when connects exhausted",
    )
    kwork_pause_auto: bool = Field(
        default=True,
        alias="KWORK_PAUSE_AUTO",
        description="Auto-detect connects limit and resume date from Kwork UI",
    )
    kwork_pause_until: str = Field(
        default="",
        alias="KWORK_PAUSE_UNTIL",
        description="Manual resume date override (YYYY-MM-DD); used when KWORK_PAUSE_AUTO=false",
    )
    kwork_pause_timezone: str = Field(
        default="Europe/Moscow",
        alias="KWORK_PAUSE_TIMEZONE",
    )
    kwork_pause_check_interval_hours: int = Field(
        default=6,
        alias="KWORK_PAUSE_CHECK_INTERVAL_HOURS",
    )
    kwork_pause_state_file: str = Field(
        default="data/kwork_connects_pause.json",
        alias="KWORK_PAUSE_STATE_FILE",
    )
    kwork_inbox_check_enabled: bool = Field(
        default=True,
        alias="KWORK_INBOX_CHECK_ENABLED",
        description="Poll Kwork inbox for new client messages and notify via Telegram",
    )
    kwork_inbox_check_interval_minutes: int = Field(
        default=15,
        alias="KWORK_INBOX_CHECK_INTERVAL_MINUTES",
    )
    upwork_inbox_check_enabled: bool = Field(
        default=True,
        alias="UPWORK_INBOX_CHECK_ENABLED",
        description="Poll Upwork messages and notify via Telegram approval cards",
    )
    upwork_inbox_check_interval_minutes: int = Field(
        default=15,
        alias="UPWORK_INBOX_CHECK_INTERVAL_MINUTES",
    )
    job_processing_lease_seconds: int = Field(
        default=900,
        ge=60,
        alias="JOB_PROCESSING_LEASE_SECONDS",
    )
    job_processing_c052_drill_hold_seconds: int = Field(
        default=0,
        ge=0,
        le=600,
        alias="JOBPILOT_C052_DRILL_HOLD_SECONDS",
        description="When >0 and JOBPILOT_C052_COMPOSE_DRILL=1, fake-platform jobs sleep after claim (compose C052 drill only).",
    )
    job_processing_backoff_seconds: int = Field(
        default=120,
        ge=10,
        alias="JOB_PROCESSING_BACKOFF_SECONDS",
    )
    job_processing_max_attempts: int = Field(
        default=5,
        ge=1,
        alias="JOB_PROCESSING_MAX_ATTEMPTS",
    )
    quota_job_recovery_enabled: bool = Field(
        default=True,
        alias="QUOTA_JOB_RECOVERY_ENABLED",
        description="Recheck quota-failed jobs for closure and return open ones to the queue",
    )
    quota_job_recovery_interval_minutes: int = Field(
        default=15,
        ge=5,
        alias="QUOTA_JOB_RECOVERY_INTERVAL_MINUTES",
    )
    quota_job_recovery_cooldown_minutes: int = Field(
        default=15,
        ge=1,
        alias="QUOTA_JOB_RECOVERY_COOLDOWN_MINUTES",
    )
    quota_job_recovery_batch_size: int = Field(
        default=20,
        ge=1,
        le=50,
        alias="QUOTA_JOB_RECOVERY_BATCH_SIZE",
    )
    kwork_pause_block_inbox_on_connects: bool = Field(
        default=False,
        alias="KWORK_PAUSE_BLOCK_INBOX_ON_CONNECTS",
        description="When true, connects-exhausted pause also stops inbox polling",
    )
    send_attempt_max_attempts: int = Field(
        default=5,
        ge=1,
        alias="SEND_ATTEMPT_MAX_ATTEMPTS",
    )
    send_attempt_lease_seconds: int = Field(
        default=180,
        ge=30,
        alias="SEND_ATTEMPT_LEASE_SECONDS",
    )
    send_attempt_base_backoff_seconds: int = Field(
        default=60,
        ge=1,
        alias="SEND_ATTEMPT_BASE_BACKOFF_SECONDS",
    )
    notification_outbox_max_attempts: int = Field(
        default=8,
        ge=1,
        alias="NOTIFICATION_OUTBOX_MAX_ATTEMPTS",
    )
    notification_outbox_lease_seconds: int = Field(
        default=120,
        ge=10,
        alias="NOTIFICATION_OUTBOX_LEASE_SECONDS",
    )
    notification_outbox_base_backoff_seconds: int = Field(
        default=30,
        ge=1,
        alias="NOTIFICATION_OUTBOX_BASE_BACKOFF_SECONDS",
    )
    memory_index_lease_seconds: int = Field(
        default=120,
        ge=10,
        alias="MEMORY_INDEX_LEASE_SECONDS",
    )
    kwork_inbox_state_file: str = Field(
        default="data/kwork_inbox_state.json",
        alias="KWORK_INBOX_STATE_FILE",
    )
    upwork_inbox_state_file: str = Field(
        default="data/upwork_inbox_state.json",
        alias="UPWORK_INBOX_STATE_FILE",
    )
    upwork_connects_state_file: str = Field(
        default="data/upwork_connects.json",
        alias="UPWORK_CONNECTS_STATE_FILE",
    )

    min_score_threshold: int = Field(default=35, alias="MIN_SCORE_THRESHOLD")
    job_max_age_hours: int = Field(
        default=168,
        ge=1,
        alias="JOB_MAX_AGE_HOURS",
        description="Skip proposal generation for jobs older than this many hours",
    )
    job_skip_expired_deadlines: bool = Field(
        default=True,
        alias="JOB_SKIP_EXPIRED_DEADLINES",
    )

    scoring_weights: str = Field(
        default='{"skill_match":0.30,"budget":0.20,"complexity":0.15,"client_quality":0.20,"competition":0.15}',
        alias="SCORING_WEIGHTS",
    )
    learning_min_outcomes: int = Field(
        default=10,
        ge=1,
        alias="LEARNING_MIN_OUTCOMES",
        description="Minimum recorded outcomes before activating learned scoring weights",
    )
    learning_min_positive_outcomes: int = Field(
        default=3,
        ge=0,
        alias="LEARNING_MIN_POSITIVE_OUTCOMES",
        description="Minimum replied+hired outcomes before activating learned weights",
    )
    learning_min_hired_outcomes: int = Field(
        default=1,
        ge=0,
        alias="LEARNING_MIN_HIRED_OUTCOMES",
        description="Minimum hired outcomes before activating learned weights",
    )
    learning_max_weight_delta: float = Field(
        default=0.20,
        ge=0.0,
        le=1.0,
        alias="LEARNING_MAX_WEIGHT_DELTA",
        description="Max absolute per-criterion change vs active/default weights",
    )
    embedding_provider: str = Field(
        default="openai",
        alias="EMBEDDING_PROVIDER",
        description="Embedding API for Qdrant (independent from LLM_PROVIDER)",
    )
    embedding_model: str = Field(
        default="text-embedding-3-small",
        alias="EMBEDDING_MODEL",
    )
    embedding_dimensions: int = Field(
        default=1536,
        ge=1,
        alias="EMBEDDING_DIMENSIONS",
    )

    @field_validator(
        "upwork_developer_job_success",
        "upwork_developer_hours_billed",
        "upwork_developer_earnings_usd",
        "upwork_developer_hourly_rate",
        mode="before",
    )
    @classmethod
    def _empty_optional_float(cls, value: object) -> object:
        if value is None or value == "":
            return None
        return value

    @field_validator("generic_scraper_selectors")
    @classmethod
    def _validate_generic_scraper_selectors(cls, value: str) -> str:
        try:
            parsed = json.loads(value or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(
                "GENERIC_SCRAPER_SELECTORS must be valid JSON (object of CSS selector strings)"
            ) from exc
        if not isinstance(parsed, dict):
            # Pydantic wraps ValueError in ValidationError; TypeError escapes validation.
            raise ValueError("GENERIC_SCRAPER_SELECTORS must be a JSON object")  # noqa: TRY004
        return value


def _drop_legacy_shell_database_url() -> None:
    """README/compose use host 5434; stale shell exports often still point at 5433."""
    import os

    url = os.environ.get("DATABASE_URL", "")
    if ":5433/" in url:
        os.environ.pop("DATABASE_URL", None)


def _drop_invalid_generic_scraper_selectors_env() -> None:
    """Prefer .env when the process environment has a dotenv-mangled selectors string."""
    import os

    raw = os.environ.get("GENERIC_SCRAPER_SELECTORS")
    if not raw:
        return
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return
    except json.JSONDecodeError:
        pass
    os.environ.pop("GENERIC_SCRAPER_SELECTORS", None)


@lru_cache
def get_settings() -> Settings:
    _drop_legacy_shell_database_url()
    _drop_invalid_generic_scraper_selectors_env()
    return Settings()
