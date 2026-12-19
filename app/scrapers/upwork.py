"""Upwork scraper using the authenticated browser session."""

import re

import structlog

from app.config import get_settings
from app.schemas.job import ClientInfo, NormalizedJob
from app.scrapers.generic import GenericMarketplaceScraper

logger = structlog.get_logger(__name__)


def parse_upwork_client_stats(text: str) -> dict:
    lower = text.lower()
    payment_verified = "payment verified" in lower and "payment unverified" not in lower
    rating_match = re.search(r"Rating is\s+([0-5](?:\.\d+)?)\s+out of 5", text, re.IGNORECASE)
    rating = float(rating_match.group(1)) if rating_match else None
    spent_match = re.search(
        r"\$\s*([\d,]+(?:\.\d+)?)\s*([KkMm])?\s*\+?\s*spent",
        text,
        re.IGNORECASE,
    )
    spent = 0.0
    if spent_match:
        spent = float(spent_match.group(1).replace(",", ""))
        suffix = (spent_match.group(2) or "").lower()
        if suffix == "k":
            spent *= 1000
        elif suffix == "m":
            spent *= 1_000_000
    return {
        "rating": rating,
        "payment_verified": payment_verified,
        "total_spent_usd": spent,
    }


def _money_value(number: str, suffix: str | None) -> float:
    value = float(number.replace(",", ""))
    normalized = (suffix or "").lower()
    if normalized == "k":
        value *= 1000
    elif normalized == "m":
        value *= 1_000_000
    return value


def parse_upwork_client_detail(text: str) -> dict:
    """Read the expanded About-the-client block on an Upwork job page."""
    lower = text.lower()
    payment_verified = (
        "payment method verified" in lower
        and "payment method not verified" not in lower
    )
    phone_verified = (
        "phone number verified" in lower
        and "phone number not verified" not in lower
    )
    rating = None
    reviews_count = None
    review_match = re.search(
        r"([0-5](?:\.\d+)?)\s+of\s+(\d+)\s+reviews?",
        text,
        re.IGNORECASE,
    )
    if review_match:
        rating = float(review_match.group(1))
        reviews_count = int(review_match.group(2))
    else:
        rating_match = re.search(
            r"Rating is\s+([0-5](?:\.\d+)?)\s+out of 5",
            text,
            re.IGNORECASE,
        )
        if rating_match:
            rating = float(rating_match.group(1))
    jobs_match = re.search(r"(\d[\d,]*)\s+jobs?\s+posted", text, re.IGNORECASE)
    hire_match = re.search(r"(\d{1,3})%\s+hire rate", text, re.IGNORECASE)
    open_match = re.search(r"(\d+)\s+open\s+jobs?", text, re.IGNORECASE)
    spent_match = re.search(
        r"\$\s*([\d,]+(?:\.\d+)?)\s*([KkMm])?\s*\+?\s*total\s+spent",
        text,
        re.IGNORECASE,
    )
    hires_match = re.search(r"(\d[\d,]*)\s+hires?\b", text, re.IGNORECASE)
    active_match = re.search(r"(\d+)\s+active\b", text, re.IGNORECASE)
    return {
        "payment_verified": payment_verified,
        "phone_verified": phone_verified,
        "rating": rating,
        "reviews_count": reviews_count,
        "jobs_posted": int(jobs_match.group(1).replace(",", "")) if jobs_match else None,
        "hire_percent": int(hire_match.group(1)) if hire_match else None,
        "open_jobs": int(open_match.group(1)) if open_match else None,
        "total_spent_usd": (
            _money_value(spent_match.group(1), spent_match.group(2))
            if spent_match
            else None
        ),
        "hires": int(hires_match.group(1).replace(",", "")) if hires_match else None,
        "active_hires": int(active_match.group(1)) if active_match else None,
    }


def parse_upwork_budget(text: str) -> tuple[float | None, float | None, str]:
    fixed = re.search(
        r"Est\.\s*budget:\s*\$([\d,]+(?:\.\d+)?)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if fixed:
        amount = float(fixed.group(1).replace(",", ""))
        return amount, amount, "USD"
    hourly = re.search(
        r"Hourly:\s*\$([\d,]+(?:\.\d+)?)\s*-\s*\$([\d,]+(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    )
    if hourly:
        low = float(hourly.group(1).replace(",", ""))
        high = float(hourly.group(2).replace(",", ""))
        return min(low, high), max(low, high), "USD"
    return None, None, "USD"


class UpworkScraper(GenericMarketplaceScraper):
    platform = "upwork"

    def __init__(self) -> None:
        settings = get_settings()
        super().__init__(
            url=settings.upwork_search_url,
            selectors={
                "job_card": "article.job-tile, [data-test='job-tile'], .job-tile",
                "title": (
                    "h2.job-tile-title a, h2.job-tile-title, h2, "
                    "[data-test*='job-tile-title']"
                ),
                "description": (
                    "[data-test*='JobDescription'], [data-test='job-description-text'], "
                    ".job-description, .description, p.rr-mask"
                ),
                "budget": "[data-test='budget'], .budget, .job-budget",
                "skills": (
                    "[data-test*='JobAttrs'] .token, .token, "
                    "[data-test='skill'], .skill, .skill-tag"
                ),
                "deadline": (
                    "time, [data-test='job-pubilshed-date'], "
                    "[data-test*='duration'], .posted-on"
                ),
                "client": (
                    "[data-test='JobInfoClient'], [data-test*='client'], .client-name"
                ),
                "link": "a[href*='/jobs/'], a",
            },
        )
        logger.info("JobPilot AI Upwork scraper initialized")

    def _search_urls(self) -> list[str]:
        raw = (get_settings().upwork_search_urls or "").strip()
        if raw:
            urls = [part.strip() for part in raw.split(",") if part.strip()]
            if urls:
                return urls
        return [self._url]

    def _tile_client_eligible_for_detail(self, job: NormalizedJob) -> bool:
        client = job.client
        if not client:
            return False
        metadata = client.metadata or {}
        settings = get_settings()
        return bool(
            metadata.get("payment_verified")
            and (client.rating or 0) >= settings.client_min_rating
            and float(metadata.get("total_spent_usd") or 0)
            >= settings.upwork_client_min_total_spent
        )

    async def _extract_card(self, card, index: int):
        job = await super()._extract_card(card, index)
        if job is None:
            return job
        try:
            tile_text = (await card.inner_text()) or ""
            client_text = ""
            client_locator = card.locator("[data-test='JobInfoClient']").first
            if await client_locator.count() > 0:
                client_text = (await client_locator.inner_text()) or ""
            stats = parse_upwork_client_stats(client_text or tile_text)
            budget_min, budget_max, currency = parse_upwork_budget(tile_text)
            completed_paid = int(
                bool(stats["payment_verified"] and stats["total_spent_usd"] > 0)
            )
            client = ClientInfo(
                name=None,
                external_id=None,
                rating=stats["rating"],
                reviews_count=0,
                metadata={
                    "stats_source": "upwork_job_tile_v1",
                    "payment_verified": stats["payment_verified"],
                    "total_spent_usd": stats["total_spent_usd"],
                    "completed_paid_orders": completed_paid,
                },
            )
            updates: dict = {"client": client}
            if budget_min is not None:
                updates.update(
                    {
                        "budget_min": budget_min,
                        "budget_max": budget_max,
                        "budget_currency": currency,
                    }
                )
            return job.model_copy(update=updates)
        except Exception as exc:
            logger.warning("Upwork client stats extraction failed", error=str(exc))
            return job

    async def _enrich_client_detail(self, page, job: NormalizedJob) -> NormalizedJob:
        if not job.url:
            return job
        try:
            await page.goto(job.url, wait_until="domcontentloaded", timeout=45000)
            container = page.locator('[data-test="about-client-container"]').first
            try:
                await container.wait_for(state="visible", timeout=25000)
            except Exception:
                logger.warning(
                    "Upwork About-the-client block missing",
                    title=job.title,
                    url=job.url,
                )
                return job
            detail = parse_upwork_client_detail(await container.inner_text())
        except Exception as exc:
            logger.warning(
                "Upwork client detail enrichment failed",
                title=job.title,
                error=str(exc),
            )
            return job
        existing = job.client or ClientInfo()
        metadata = dict(existing.metadata or {})
        for key in (
            "payment_verified",
            "phone_verified",
            "jobs_posted",
            "hire_percent",
            "open_jobs",
            "total_spent_usd",
            "hires",
            "active_hires",
        ):
            value = detail.get(key)
            if value is not None:
                metadata[key] = value
        metadata["stats_source"] = "upwork_job_detail_v1"
        if detail.get("hires") is not None:
            metadata["completed_paid_orders"] = detail["hires"]
        if detail.get("jobs_posted") is not None:
            metadata["projects_posted"] = detail["jobs_posted"]
        client = existing.model_copy(
            update={
                "rating": detail["rating"] if detail["rating"] is not None else existing.rating,
                "reviews_count": (
                    detail["reviews_count"]
                    if detail["reviews_count"] is not None
                    else existing.reviews_count
                ),
                "metadata": metadata,
            }
        )
        return job.model_copy(update={"client": client})

    async def _launch_browser(self, proxy: str | None = None):
        from app.services.upwork_browser import launch_browser, login

        settings = get_settings()
        playwright, browser, page = await launch_browser(proxy=proxy)
        if (
            settings.upwork_scrape_login
            and settings.upwork_email
            and settings.upwork_password
        ):
            try:
                if not await login(
                    page,
                    settings.upwork_email,
                    settings.upwork_password,
                ):
                    logger.warning("Upwork login skipped, continuing with saved session")
            except Exception as exc:
                logger.warning("Upwork login failed", error=str(exc))
        return playwright, browser, page

    async def _close_browser(self, playwright, browser) -> None:
        from app.services.upwork_browser import close_browser

        await close_browser(playwright, browser)

    async def scrape(self) -> list[NormalizedJob]:
        from app.services.upwork_browser import upwork_browser_proxy_candidates

        settings = get_settings()
        candidates = upwork_browser_proxy_candidates(settings) or [None]
        jobs: list[NormalizedJob] = []
        for proxy in candidates:
            playwright = browser = None
            try:
                playwright, browser, page = await self._launch_browser(proxy=proxy)
                seen_ids: set[str] = set()
                for search_url in self._search_urls():
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
                    try:
                        await page.wait_for_selector(self._selectors["job_card"], timeout=20000)
                    except Exception:
                        logger.warning("Upwork search page has no job cards", url=search_url)
                    await page.wait_for_timeout(1500)
                    cards = page.locator(self._selectors["job_card"])
                    count = await cards.count()
                    logger.info(
                        "Upwork scraper found cards",
                        count=count,
                        url=search_url,
                    )
                    for index in range(min(count, 50)):
                        job = await self._extract_card(cards.nth(index), index)
                        if job and job.external_id not in seen_ids:
                            jobs.append(job)
                            seen_ids.add(job.external_id)
                    if len(jobs) >= 50:
                        break
                if jobs:
                    enriched: list[NormalizedJob] = []
                    for job in jobs:
                        if self._tile_client_eligible_for_detail(job):
                            enriched.append(await self._enrich_client_detail(page, job))
                        else:
                            enriched.append(job)
                    jobs = enriched
                    return jobs
            except Exception as exc:
                logger.error("Upwork scraper failed", error=str(exc), url=self._url)
            finally:
                if playwright is not None and browser is not None:
                    await self._close_browser(playwright, browser)
        return jobs
