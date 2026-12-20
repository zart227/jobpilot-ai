"""Evidence-based eligibility rules for the first-review strategy."""
import hashlib
import json
import math
import re
import uuid

from app.config import Settings, get_settings

REVIEW_WEIGHTS = {
    "skill_match": 0.25, "budget": 0.05, "complexity": 0.35,
    "client_quality": 0.25, "competition": 0.10,
}


def review_max_working_hours(settings: Settings | None = None) -> float:
    settings = settings or get_settings()
    return float(settings.review_max_hours)


def review_max_calendar_days(settings: Settings | None = None) -> float:
    settings = settings or get_settings()
    return float(getattr(settings, "review_max_calendar_days", 7.0))


def _limit_label(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def review_first_ineligible_reason(settings: Settings | None = None) -> str:
    cap = review_max_working_hours(settings)
    days_cap = review_max_calendar_days(settings)
    return (
        "Не подтверждены простой объём, цена, "
        f"срок до {_limit_label(days_cap)} дней и трудозатраты до {_limit_label(cap)} рабочих часов"
    )


def assessment_hours_within_review_cap(
    hours: object,
    settings: Settings | None = None,
) -> bool:
    if type(hours) not in (int, float) or not math.isfinite(hours):
        return False
    return 0 < hours <= review_max_working_hours(settings)


def kwork_opportunity_fingerprint(job: dict) -> str:
    """Bind an assessment to the job and buyer facts actually supplied to the filter."""
    fields = (
        "id", "title", "description", "budget_min", "budget_max", "budget_currency", "url",
        "client_id", "client_projects_posted", "client_hire_percent", "client_stats_source",
        "client_evidence_revision", "listing_revision",
    )
    values = {key: job.get(key) for key in fields}
    values["skills"] = job.get("skills") or []
    encoded = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def kwork_assessment_rejection(
    job: dict,
    assessment: object,
    *,
    ignore_stale: bool = False,
) -> str | None:
    """Reject stale, legacy, incomplete or ineligible Kwork assessments before sending."""
    if job.get("platform") != "kwork":
        return None
    if client_rejection(job, 0, 0):
        return "buyer_not_eligible"
    if not isinstance(assessment, dict) or assessment.get("relevant") is not True:
        return "assessment_required"
    try:
        revision = assessment.get("assessment_id")
        if not isinstance(revision, str) or str(uuid.UUID(revision)) != revision:
            return "assessment_required"
    except (ValueError, AttributeError):
        return "assessment_required"
    fingerprint_mismatch = assessment.get("source_fingerprint") != kwork_opportunity_fingerprint(job)
    if fingerprint_mismatch and not ignore_stale:
        return "assessment_stale"
    hours, days = assessment.get("estimated_hours"), assessment.get("estimated_calendar_days")
    max_days = review_max_calendar_days()
    if (
        not assessment_hours_within_review_cap(hours)
        or type(days) not in (int, float) or not math.isfinite(days) or not 0 < days <= max_days
        or assessment.get("scope_clear") is not True or assessment.get("complexity") != "simple"
    ):
        return "assessment_ineligible"
    price = assessment.get("minimum_price_rub")
    if type(price) is not int or price < 500:
        return "assessment_ineligible"
    cap = job.get("budget_max")
    if cap is not None and price > cap:
        return "assessment_ineligible"
    return None


async def kwork_job_facts(session, job) -> dict:
    from app.db.models import Client

    client = await session.get(Client, job.client_id) if job.client_id else None
    metadata = (client.metadata_ or {}) if client else {}
    return {
        "id": str(job.id), "platform": job.platform, "title": job.title,
        "description": job.description, "budget_min": float(job.budget_min) if job.budget_min else None,
        "budget_max": float(job.budget_max) if job.budget_max else None,
        "budget_currency": job.budget_currency,
        "url": job.url,
        "skills": job.skills or [],
        "client_id": str(job.client_id) if job.client_id else None,
        "client_name": client.name if client else None,
        "client_rating": float(client.rating) if client and client.rating is not None else None,
        "client_projects_posted": metadata.get("projects_posted"),
        "client_hire_percent": metadata.get("hire_percent"),
        "client_stats_source": metadata.get("stats_source"),
        "client_evidence_revision": metadata.get("_evidence_revision"),
        "listing_revision": (job.raw_data or {}).get("listing_revision"),
    }


async def kwork_job_assessment_rejection(
    session,
    job,
    *,
    ignore_stale: bool = False,
) -> str | None:
    if job.platform != "kwork":
        return None
    facts = await kwork_job_facts(session, job)
    return kwork_assessment_rejection(
        facts,
        (job.raw_data or {}).get("opportunity_assessment"),
        ignore_stale=ignore_stale,
    )


def client_rejection(
    job: dict,
    minimum_rating: float,
    minimum_paid: int,
    minimum_total_spent: float | None = None,
    minimum_hire_percent: float | None = None,
) -> str | None:
    if job.get("platform") == "kwork":
        if job.get("client_stats_source") != "kwork_buyer_block_v1":
            return "Статистика заказчика не подтверждена проверенным блоком карточки"
        projects = job.get("client_projects_posted")
        hired = job.get("client_hire_percent")
        if type(projects) is not int or type(hired) is not int:
            return "Нет подтверждённых данных карточки заказчика о проектах и найме"
        if projects < 5 or not 50 <= hired <= 100:
            return "Заказчик не соответствует порогу: от 5 проектов и найм от 50%"
        return None
    if job.get("platform") == "upwork":
        if job.get("client_stats_source") not in (
            "upwork_job_tile_v1",
            "upwork_job_detail_v1",
        ):
            return "Статистика заказчика Upwork не подтверждена"
        if job.get("client_payment_verified") is not True:
            return "Оплата заказчика Upwork не подтверждена"
        try:
            rating = float(job.get("client_rating"))
            spent = float(job.get("client_total_spent_usd"))
            paid = int(job.get("client_completed_paid_orders"))
        except (TypeError, ValueError, OverflowError):
            return "Не подтверждены рейтинг, оплата и история заказчика Upwork"
        if not math.isfinite(rating) or not minimum_rating <= rating <= 5:
            return f"Рейтинг заказчика Upwork ниже {minimum_rating}/5 или не подтверждена шкала"
        threshold = minimum_total_spent if minimum_total_spent is not None else 0.0
        if not math.isfinite(spent) or spent < threshold:
            return f"Заказчик Upwork потратил меньше ${threshold:g}"
        if paid < minimum_paid:
            return f"Нет подтверждения минимум {minimum_paid} оплаченной сделки у заказчика Upwork"
        if minimum_hire_percent is not None:
            try:
                hire_percent = float(job.get("client_hire_percent"))
            except (TypeError, ValueError, OverflowError):
                return "Не подтверждён процент найма заказчика Upwork"
            if not math.isfinite(hire_percent) or hire_percent < minimum_hire_percent:
                return f"Процент найма заказчика Upwork ниже {minimum_hire_percent:g}%"
        return None
    rating = job.get("client_rating")
    paid = job.get("client_completed_paid_orders")
    try:
        rating = float(rating)
        paid = int(paid)
    except (TypeError, ValueError, OverflowError):
        return "Не подтверждены рейтинг заказчика и выполненные оплаченные заказы"
    if not math.isfinite(rating) or not minimum_rating <= rating <= 5:
        return f"Рейтинг заказчика ниже {minimum_rating}/5 или не подтверждена шкала"
    if paid < minimum_paid:
        return f"Нет подтверждения минимум {minimum_paid} выполненного оплаченного заказа"
    return None


_ENGLISH_RANK = {
    "basic": 1,
    "conversational": 2,
    "fluent": 3,
    "native": 4,
    "native or bilingual": 4,
}


def _optional_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def upwork_qualification_rejection(job: dict, settings) -> str | None:
    """Reject only when a known freelancer metric clearly misses a job preference."""
    if job.get("platform") != "upwork":
        return None
    qualifications = job.get("preferred_qualifications") or {}
    if not isinstance(qualifications, dict) or not qualifications:
        return None

    talent_needed = str(qualifications.get("talent_type") or "").strip().lower()
    talent_have = str(getattr(settings, "upwork_developer_talent_type", "") or "").strip().lower()
    if talent_needed in {"independent", "agency"} and talent_have and talent_needed != talent_have:
        return f"Заказчик Upwork предпочитает {talent_needed}, профиль: {talent_have}"

    jss_min = _optional_float(qualifications.get("job_success_min"))
    jss_have = _optional_float(getattr(settings, "upwork_developer_job_success", None))
    if jss_min is not None and jss_have is not None and jss_have < jss_min:
        return f"Требуется Job Success Score от {jss_min:g}%, в профиле {jss_have:g}%"

    hours_min = _optional_float(qualifications.get("hours_billed_min"))
    hours_have = _optional_float(getattr(settings, "upwork_developer_hours_billed", None))
    if hours_min is not None and hours_have is not None and hours_have < hours_min:
        return f"Требуется от {hours_min:g} часов на Upwork, в профиле {hours_have:g}"

    earned_min = _optional_float(qualifications.get("earnings_min_usd"))
    earned_have = _optional_float(getattr(settings, "upwork_developer_earnings_usd", None))
    if earned_min is not None and earned_have is not None and earned_have < earned_min:
        return f"Требуется заработок на Upwork от ${earned_min:g}, в профиле ${earned_have:g}"

    english_needed = str(qualifications.get("english_level") or "").strip().lower()
    english_have = str(getattr(settings, "upwork_developer_english", "") or "").strip().lower()
    if english_needed and english_have:
        needed_rank = _ENGLISH_RANK.get(english_needed)
        have_rank = _ENGLISH_RANK.get(english_have)
        if needed_rank and have_rank and have_rank < needed_rank:
            return f"Требуется английский {english_needed}, в профиле {english_have}"

    location_needed = str(qualifications.get("location") or "").strip().lower()
    location_have = str(getattr(settings, "upwork_developer_location", "") or "").strip().lower()
    if (
        location_needed
        and location_have
        and location_have not in location_needed
        and location_needed not in location_have
    ):
        return (
            "Локация профиля Upwork не совпадает с предпочтением заказчика: "
            f"{qualifications.get('location')}"
        )
    return None


def parse_buyer_history(text: str) -> dict:
    """Only explicit buyer labels count; seller reviews and closed projects do not."""
    text = text.replace("\xa0", " ")
    rating = re.search(r"Рейтинг\s+(?:покупателя|заказчика)\s*[:\n]?\s*([0-5](?:[.,]\d+)?)\s*(?:/\s*5|из\s*5)", text, re.IGNORECASE)
    paid = re.search(r"(?:Выполнено\s+и\s+оплачено\s+заказов|Завершено\s+и\s+оплачено\s+заказов)\s*[:\n]?\s*(\d+)", text, re.IGNORECASE)
    return {
        "rating": float(rating[1].replace(",", ".")) if rating else None,
        "completed_paid_orders": int(paid[1]) if paid else None,
    }


def parse_kwork_card_buyer_stats(text: str) -> dict:
    """Read the listing's project count and hire percentage without inferring payments."""
    text = text.replace("\xa0", " ")
    projects = list(re.finditer(r"Размещено\s+проектов\s+на\s+бирже\s*:\s*([0-9](?:[ \t]*[0-9])*)", text, re.IGNORECASE))
    hired = list(re.finditer(r"Нанято\s*:\s*(\d{1,3})\s*%", text, re.IGNORECASE))
    result = {}
    if len(projects) == 1:
        result["projects_posted"] = int(re.sub(r"\s", "", projects[0][1]))
    if len(hired) == 1 and 0 <= int(hired[0][1]) <= 100:
        result["hire_percent"] = int(hired[0][1])
    return result
