"""Detect whether a marketplace job is still open before reprocessing."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from uuid import UUID

import structlog

from app.services.fl_ru_browser import _FL_RU_CLOSED_BODY_MARKERS
from app.services.kwork_browser import _order_closed_in_body
from app.services.upwork_browser import _upwork_order_closed_in_body

logger = structlog.get_logger(__name__)

JOB_CLOSED = "closed"
JOB_OPEN = "open"
JOB_UNKNOWN = "unknown"

_KWORK_OPEN_MARKERS = ("предложить услугу",)
_UPWORK_OPEN_MARKERS = ("apply now", "submit a proposal", "send a proposal")
_FL_RU_OPEN_MARKERS = ("откликнуться",)
_WEBLANCER_OPEN_MARKERS = ("открыт", "активен", "активный", "подать заявку")


def classify_job_availability(platform: str, body: str) -> str:
    """Classify a job page as closed, open, or unknown from visible text."""
    text = body or ""
    lowered = text.lower()
    if platform == "upwork":
        if _upwork_order_closed_in_body(text):
            return JOB_CLOSED
        if any(marker in lowered for marker in _UPWORK_OPEN_MARKERS):
            return JOB_OPEN
        return JOB_UNKNOWN
    if platform == "kwork":
        if _order_closed_in_body(text):
            return JOB_CLOSED
        if "оставить отзыв" in lowered and not any(marker in lowered for marker in _KWORK_OPEN_MARKERS):
            return JOB_CLOSED
        if any(marker in lowered for marker in _KWORK_OPEN_MARKERS):
            return JOB_OPEN
        return JOB_UNKNOWN
    if platform == "fl_ru":
        if any(marker in lowered for marker in _FL_RU_CLOSED_BODY_MARKERS):
            return JOB_CLOSED
        if any(marker in lowered for marker in _FL_RU_OPEN_MARKERS):
            return JOB_OPEN
        return JOB_UNKNOWN
    if platform == "weblancer":
        if "выбранный исполнитель" in lowered or "выбранные исполнители" in lowered:
            return JOB_CLOSED
        if "заверш" in lowered and "статус" in lowered:
            return JOB_CLOSED
        if any(marker in lowered for marker in _WEBLANCER_OPEN_MARKERS):
            return JOB_OPEN
        return JOB_UNKNOWN
    return JOB_UNKNOWN


async def probe_jobs_availability(jobs: list[Any]) -> dict[UUID, str]:
    """Open each job page and classify availability. Probe errors stay unknown."""
    grouped: dict[str, list[Any]] = defaultdict(list)
    results: dict[UUID, str] = {}
    for job in jobs:
        if not getattr(job, "url", None):
            results[job.id] = JOB_UNKNOWN
            continue
        grouped[job.platform].append(job)

    for platform, platform_jobs in grouped.items():
        try:
            results.update(await _probe_platform_jobs(platform, platform_jobs))
        except Exception as exc:
            logger.warning(
                "Quota recovery closed-job probe failed",
                platform=platform,
                error=type(exc).__name__,
                count=len(platform_jobs),
            )
            for job in platform_jobs:
                results.setdefault(job.id, JOB_UNKNOWN)
    return results


async def _probe_platform_jobs(platform: str, jobs: list[Any]) -> dict[UUID, str]:
    if platform == "kwork":
        from app.services.kwork_browser import close_browser, launch_browser
    elif platform == "upwork":
        from app.services.upwork_browser import close_browser, launch_browser
    elif platform == "fl_ru":
        from app.services.fl_ru_browser import close_browser, launch_browser
    elif platform == "weblancer":
        from app.services.weblancer_browser import close_browser, launch_browser
    else:
        return {job.id: JOB_UNKNOWN for job in jobs}

    playwright = browser = page = None
    results: dict[UUID, str] = {}
    try:
        playwright, browser, page = await launch_browser()
        for job in jobs:
            results[job.id] = await _probe_one_job(page, job)
    finally:
        if playwright is not None and browser is not None:
            await close_browser(playwright, browser)
    return results


async def _wait_for_job_page(page: Any, platform: str) -> None:
    selectors = {
        "kwork": "text=Предложить услугу",
        "upwork": '[data-test="apply-button"], button:has-text("Apply"), button:has-text("Send a proposal")',
        "fl_ru": "text=Откликнуться",
        "weblancer": "text=Подать заявку",
    }
    selector = selectors.get(platform)
    try:
        if selector:
            await page.wait_for_selector(selector, timeout=8000)
            return
    except Exception:
        pass
    await page.wait_for_timeout(2500)


async def _probe_one_job(page: Any, job: Any) -> str:
    try:
        await page.goto(job.url, wait_until="domcontentloaded", timeout=60000)
        await _wait_for_job_page(page, job.platform)
        body = await page.inner_text("body")
        status = classify_job_availability(job.platform, body)
        if status == JOB_UNKNOWN:
            await page.wait_for_timeout(3000)
            body = await page.inner_text("body")
            status = classify_job_availability(job.platform, body)
        if job.platform == "weblancer" and status == JOB_UNKNOWN:
            from app.services.weblancer_send import _page_order_closed

            if await _page_order_closed(page):
                status = JOB_CLOSED
        logger.info(
            "Quota recovery closed-job probe",
            job_id=str(job.id),
            platform=job.platform,
            availability=status,
        )
        return status
    except Exception as exc:
        logger.warning(
            "Quota recovery job page probe failed",
            job_id=str(job.id),
            platform=job.platform,
            error=type(exc).__name__,
        )
        return JOB_UNKNOWN
