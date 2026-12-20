
import uuid

import structlog

from app.config import get_settings
from app.llm.errors import LLMServiceError
from app.llm.provider import get_simple_llm_provider
from app.schemas.agent_state import JobPilotState
from app.schemas.llm_outputs import parse_filter_output
from app.services.opportunity_policy import (
    assessment_hours_within_review_cap,
    client_rejection,
    kwork_opportunity_fingerprint,
    review_first_ineligible_reason,
    review_max_calendar_days,
    review_max_working_hours,
    upwork_qualification_rejection,
)
from app.services.pipeline_llm_ledger import append_stage_log
from app.utils.developer_profile import resolve_developer_profile
from app.utils.formatting import format_budget

logger = structlog.get_logger(__name__)

SYSTEM_PROMPT = """Determine if a freelance job posting is relevant for the developer profile.

Respond ONLY with valid JSON:
{"relevant": true/false, "reason": "brief explanation", "task_summary_ru": "краткая суть задачи на русском, 1-2 предложения"}

Rules:
- Accept any simple programming task: web, backend, frontend, fullstack, scripts, parsers, APIs, bots, data processing, fixes and small integrations
- The listed skills are examples, not a closed list. Ordinary programming in another language or framework is still relevant when the task is small and clear
- For Kwork and RUB budgets: small fixed budgets (from 500 RUB) are OK for MVP tasks; do not reject only because budget looks low in rubles
- Reject jobs that require excluded skills (see developer profile) as the primary stack, e.g. n8n-only, Make.com-only or Zapier-only setup
- Reject: spam, non-programming work (design-only, SEO-only, copywriting-only, ads, SMM), illegal content
- When the title is a small programming task even if the description is short, lean toward relevant=true"""


class FilterAgent:
    def __init__(self) -> None:
        self._settings = get_settings()
        self._llm = get_simple_llm_provider()
        self._excluded = [
            s.strip().lower()
            for s in self._settings.developer_excluded_skills.split(",")
            if s.strip()
        ]

    def _matches_excluded_skill(self, job: dict) -> str | None:
        text = f"{job.get('title', '')} {job.get('description', '')}".lower()
        for skill in self._excluded:
            if skill in text:
                return skill
        return None

    async def run(self, state: JobPilotState) -> dict:
        job = state.get("job_data", {})
        platform = job.get("platform")
        profile = resolve_developer_profile(self._settings, platform)
        fl_ru_simple = platform == "fl_ru" and self._settings.fl_ru_simple_orders_only
        weblancer_simple = (
            platform == "weblancer" and self._settings.weblancer_simple_orders_only
        )
        quick_review = (
            self._settings.review_first_mode
            or platform == "kwork"
            or fl_ru_simple
            or weblancer_simple
        )
        if quick_review and platform in ("kwork", "upwork"):
            reason = client_rejection(
                job,
                self._settings.client_min_rating,
                self._settings.client_min_paid_orders,
                getattr(self._settings, "upwork_client_min_total_spent", 0.0),
                getattr(self._settings, "upwork_client_min_hire_percent", 0.0),
            )
            if reason:
                return {"is_relevant": False, "relevance_reason": reason}
        if platform == "upwork":
            qualification_reason = upwork_qualification_rejection(job, self._settings)
            if qualification_reason:
                return {"is_relevant": False, "relevance_reason": qualification_reason}
        if job.get("platform") == "kwork":
            from app.services.kwork_portfolio_filter import job_requires_kwork_portfolio

            requires_portfolio, portfolio_reason = job_requires_kwork_portfolio(job)
            if requires_portfolio:
                logger.info(
                    "FilterAgent rejected Kwork portfolio category",
                    title=job.get("title"),
                    reason=portfolio_reason,
                )
                return {
                    "is_relevant": False,
                    "relevance_reason": portfolio_reason,
                }

        excluded = self._matches_excluded_skill(job)
        if excluded:
            logger.info("FilterAgent rejected excluded skill", skill=excluded, title=job.get("title"))
            return {
                "is_relevant": False,
                "relevance_reason": f"Требуется {excluded}, которого нет в профиле разработчика",
            }

        skills = profile["skills"]

        description = job.get("description") or ""
        if job.get("platform") == "kwork" and (
            not description.strip() or description.strip() == (job.get("title") or "").strip()
        ):
            return {
                "is_relevant": False,
                "relevance_reason": "Полное описание задачи не получено",
            }
        if job.get("platform") == "kwork" and len(description) > 12000:
            return {
                "is_relevant": False,
                "relevance_reason": "Описание слишком длинное для полной оценки объёма",
            }

        budget_label = format_budget(
            job.get("budget_min"),
            job.get("budget_max"),
            job.get("budget_currency", "USD"),
            job.get("platform"),
        )

        user_prompt = f"""Developer profile:
Name: {profile["name"]}
Skills: {skills}
Excluded skills (do NOT accept as primary requirement): {self._settings.developer_excluded_skills}
Hourly rate: ${profile["hourly_rate"]}
Bio: {profile["bio"]}

Job posting:
Platform: {job.get('platform', 'unknown')}
Title: {job.get('title', '')}
Description: {description if job.get('platform') in ('kwork', 'upwork') else description[:2000]}
Budget: {budget_label}
Required skills: {', '.join(job.get('skills', []))}
Deadline: {job.get('deadline') or 'Not specified'}
Client: {job.get('client_name', 'Unknown')} (rating: {job.get('client_rating')})
Experience level: {job.get('experience_level') or 'Not specified'}
Preferred qualifications: {job.get('preferred_qualifications') or 'Not specified'}"""

        strategy = ""
        if quick_review:
            max_days = review_max_calendar_days(self._settings)
            max_days_label = int(max_days) if max_days == int(max_days) else max_days
            strategy = f"""
Goal: first reviews with scarce connects. Accept simple, clearly bounded programming
deliverables in any language or framework within {review_max_working_hours(self._settings)} working hours
and up to {max_days_label} calendar days. Do not require the task to use a skill from the profile list.
Prefer one bug fix, a small script, one API or site change, a parser, or a small bot change.
Reject full products, multi-feature systems, vague scope, ongoing work, unknown effort,
and non-programming tasks.
Low payment is acceptable. Never infer small effort only from a low budget or the word 'simple'.
Estimate hours from the actual deliverable, stack, testing, revisions and unknowns.
A title such as 'one bug' or 'simple' is not evidence of small effort.
If there are missing bug details, an unknown stack, or no done criteria, set scope_clear=false
and complexity to moderate or complex.
Production systems, performance work, and mixed specialist stacks are moderate or complex.
complexity=simple only for one bounded deliverable with a known stack and clear done criteria.
Return estimated_hours (number), estimated_calendar_days (number, including dependencies
and waiting time), scope_clear (boolean), complexity (simple, moderate or complex).
If calendar duration is uncertain, set estimated_calendar_days to null.
Also return task_summary_ru: a short Russian summary of the task in 1-2 sentences (max 300 characters).
For Kwork also return minimum_price_rub (integer, at least 500): the minimum reasonable
price for this specific scope, not simply the buyer's budget. Seller has no completed
Kwork orders yet: prefer the lower competitive end (at or below buyer desired budget_min),
not an inflated quote. Do not invent a clear scope.
For Kwork use exactly these JSON keys: relevant, reason, estimated_hours,
estimated_calendar_days, scope_clear, complexity, minimum_price_rub, task_summary_ru.
For FL.ru (simple-order mode) use the same keys except minimum_price_rub may be null.
"""
        try:
            response = await self._llm.complete(SYSTEM_PROMPT + strategy, user_prompt, temperature=0.2)
            parsed = parse_filter_output(response)
            relevant = parsed.relevant
            reason = parsed.reason
            needs_kwork_assessment = job.get("platform") == "kwork"
            needs_simple_assessment = (
                needs_kwork_assessment
                or fl_ru_simple
                or weblancer_simple
                or job.get("platform") == "upwork"
            )
            if quick_review:
                hours = parsed.estimated_hours
                simple_gate = (
                    parsed.complexity != "simple"
                    or parsed.estimated_calendar_days is None
                    or not 0 < parsed.estimated_calendar_days <= review_max_calendar_days(self._settings)
                )
                if needs_kwork_assessment:
                    simple_gate = simple_gate or parsed.minimum_price_rub is None
                if (not parsed.scope_clear or hours is None
                    or not assessment_hours_within_review_cap(hours, self._settings)
                    or needs_simple_assessment and simple_gate):
                    relevant = False
                    generic = review_first_ineligible_reason(self._settings)
                    detail = (parsed.reason or "").strip()
                    reason = f"{generic}: {detail}" if detail else generic
                if needs_kwork_assessment and parsed.minimum_price_rub is not None:
                    budget_cap = job.get("budget_max")
                    if budget_cap is not None and parsed.minimum_price_rub > budget_cap:
                        relevant = False
                        reason = "Минимальная оценка ИИ превышает допустимый бюджет заказчика"
            logger.info(
                "FilterAgent decision",
                relevant=relevant,
                title=job.get("title"),
            )
            return {
                "is_relevant": relevant,
                "relevance_reason": reason,
                "opportunity_assessment": {
                    "relevant": relevant,
                    "assessment_id": str(uuid.uuid4()) if needs_kwork_assessment else None,
                    "source_fingerprint": kwork_opportunity_fingerprint(job) if needs_kwork_assessment else None,
                    "estimated_hours": parsed.estimated_hours,
                    "estimated_calendar_days": parsed.estimated_calendar_days,
                    "scope_clear": parsed.scope_clear,
                    "complexity": parsed.complexity,
                    "minimum_price_rub": parsed.minimum_price_rub,
                    "task_summary_ru": parsed.task_summary_ru,
                    "reason": reason,
                },
                "llm_stage_log": append_stage_log(
                    state,
                    "filter",
                    "simple",
                    usage=self._llm.consume_last_call_usage(),
                ),
            }
        except LLMServiceError as exc:
            logger.error("FilterAgent LLM error", error=str(exc), kind=exc.kind.value)
            from app.services.pipeline_processing_errors import pipeline_error_from_exception

            return {
                **pipeline_error_from_exception(exc, stage="filter"),
                "relevance_reason": str(exc),
            }
        except Exception as exc:
            logger.error("FilterAgent failed", error=str(exc))
            from app.services.pipeline_processing_errors import pipeline_error_from_exception

            return {
                **pipeline_error_from_exception(exc, stage="filter"),
                "relevance_reason": f"FilterAgent error: {exc}",
            }


async def filter_node(state: JobPilotState) -> dict:
    agent = FilterAgent()
    return await agent.run(state)
