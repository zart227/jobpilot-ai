"""Recover jobs that stopped on LLM quota after checking they are still open."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import select

from app.config import get_settings
from app.db.models import Job, Proposal, SendAttempt
from app.db.session import AsyncSessionLocal
from app.db.workflow_states import JOB_STATUS_PERMANENT_ERROR
from app.services.job_closed import JOB_UNKNOWN, probe_jobs_availability
from app.services.job_processing import (
    decide_quota_recovery,
    defer_quota_job_recovery,
    job_eligible_for_quota_requeue,
    mark_quota_job_closed,
    requeue_quota_failed_job,
)

logger = structlog.get_logger(__name__)

ProbeFn = Callable[[list[Any]], Awaitable[dict[UUID, str]]]

_CLOSED_REASONS = {
    "kwork": "Заказ закрыт на Kwork — повторная обработка после квоты пропущена",
    "upwork": "Заказ закрыт на Upwork — повторная обработка после квоты пропущена",
    "fl_ru": "Заказ закрыт на FL.ru — повторная обработка после квоты пропущена",
    "weblancer": "Заказ закрыт на Weblancer — повторная обработка после квоты пропущена",
}


async def recover_quota_failed_jobs(*, probe: ProbeFn | None = None) -> dict[str, int]:
    settings = get_settings()
    summary = {"checked": 0, "requeued": 0, "closed": 0, "deferred": 0, "skipped": 0}
    if not settings.quota_job_recovery_enabled:
        summary["skipped"] = 1
        return summary

    probe_fn = probe or probe_jobs_availability
    async with AsyncSessionLocal() as session:
        jobs = (
            await session.scalars(
                select(Job)
                .where(
                    Job.status == JOB_STATUS_PERMANENT_ERROR,
                    Job.processing_error_type == "permanent",
                )
                .order_by(Job.updated_at.desc())
                .limit(settings.quota_job_recovery_batch_size * 3)
            )
        ).all()
        eligible: list[Job] = []
        for job in jobs:
            has_proposal = bool(
                await session.scalar(select(Proposal.id).where(Proposal.job_id == job.id).limit(1))
            )
            has_attempt = bool(
                await session.scalar(select(SendAttempt.id).where(SendAttempt.job_id == job.id).limit(1))
            )
            if job_eligible_for_quota_requeue(
                job,
                has_proposal=has_proposal,
                has_send_attempt=has_attempt,
                cooldown_minutes=settings.quota_job_recovery_cooldown_minutes,
            ):
                eligible.append(job)
            if len(eligible) >= settings.quota_job_recovery_batch_size:
                break

    if not eligible:
        return summary

    availability = await probe_fn(eligible)
    summary["checked"] = len(eligible)

    async with AsyncSessionLocal() as session:
        for job in eligible:
            has_proposal = bool(
                await session.scalar(select(Proposal.id).where(Proposal.job_id == job.id).limit(1))
            )
            has_attempt = bool(
                await session.scalar(select(SendAttempt.id).where(SendAttempt.job_id == job.id).limit(1))
            )
            action = decide_quota_recovery(
                job,
                closed_status=availability.get(job.id, JOB_UNKNOWN),
                has_proposal=has_proposal,
                has_send_attempt=has_attempt,
                cooldown_minutes=settings.quota_job_recovery_cooldown_minutes,
            )
            if action == "requeue" and await requeue_quota_failed_job(session, job.id):
                summary["requeued"] += 1
            elif action == "filter_closed" and await mark_quota_job_closed(
                session,
                job.id,
                reason=_CLOSED_REASONS.get(
                    job.platform,
                    "Заказ закрыт — повторная обработка после квоты пропущена",
                ),
            ):
                summary["closed"] += 1
            elif action == "defer" and await defer_quota_job_recovery(session, job.id):
                summary["deferred"] += 1
            else:
                summary["skipped"] += 1
        await session.commit()

    logger.info("Quota failed jobs recovery finished", **summary)
    return summary
