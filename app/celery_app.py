from datetime import timedelta

import structlog
from celery import Celery

from app.config import get_settings
from app.logging_setup import configure_application_logging

configure_application_logging()
logger = structlog.get_logger(__name__)
settings = get_settings()

celery_app = Celery(
    "jobpilot_ai",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    beat_schedule={
        "scrape-jobs-periodically": {
            "task": "app.tasks.scrape_tasks.run_all_scrapers",
            "schedule": timedelta(minutes=max(1, settings.scrape_interval_minutes)),
        },
        "refresh-kwork-pause": {
            "task": "app.tasks.scrape_tasks.refresh_kwork_pause",
            "schedule": timedelta(hours=max(1, settings.kwork_pause_check_interval_hours)),
        },
        "check-kwork-inbox": {
            "task": "app.tasks.scrape_tasks.check_kwork_inbox",
            "schedule": timedelta(minutes=max(5, settings.kwork_inbox_check_interval_minutes)),
        },
        "check-upwork-inbox": {
            "task": "app.tasks.scrape_tasks.check_upwork_inbox",
            "schedule": timedelta(minutes=max(5, settings.upwork_inbox_check_interval_minutes)),
        },
        "deliver-notification-outbox": {
            "task": "app.tasks.scrape_tasks.deliver_notification_outbox",
            "schedule": timedelta(minutes=2),
        },
        "reindex-pending-embeddings": {
            "task": "app.tasks.embedding_tasks.reindex_pending_embeddings",
            "schedule": timedelta(minutes=30),
        },
        "recover-quota-failed-jobs": {
            "task": "app.tasks.scrape_tasks.recover_quota_failed_jobs",
            "schedule": timedelta(minutes=max(5, settings.quota_job_recovery_interval_minutes)),
        },
    },
)

import app.tasks.embedding_tasks
import app.tasks.scrape_tasks  # noqa: F401
