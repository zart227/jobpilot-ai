"""Shared proposal-review text helpers for Telegram approval cards."""

from typing import Any

from app.utils.formatting import format_budget


def proposal_task_summary(job: Any) -> str:
    if isinstance(job, dict):
        assessment = job.get("opportunity_assessment") or {}
    else:
        assessment = (getattr(job, "raw_data", None) or {}).get("opportunity_assessment") or {}
    if not isinstance(assessment, dict):
        return ""
    return str(assessment.get("task_summary_ru") or "").strip()


def format_estimated_days(value: Any) -> str:
    if value is None:
        return "не указан"
    try:
        days = float(value)
    except (TypeError, ValueError):
        return "не указан"
    label = str(int(days)) if days == int(days) else f"{days:g}"
    return f"{label} дн."


def proposal_terms_line(job: Any, payload: dict) -> str:
    platform = payload.get("platform") or (
        job.get("platform") if isinstance(job, dict) else job.platform
    )
    if platform == "upwork":
        budget = format_budget(
            payload.get("budget_min") if payload.get("budget_min") is not None else (
                job.get("budget_min") if isinstance(job, dict) else job.budget_min
            ),
            payload.get("budget_max") if payload.get("budget_max") is not None else (
                job.get("budget_max") if isinstance(job, dict) else job.budget_max
            ),
            payload.get("currency")
            or (job.get("budget_currency") if isinstance(job, dict) else job.budget_currency)
            or "USD",
            "upwork",
        )
        assessment = (
            job.get("opportunity_assessment") if isinstance(job, dict) else
            ((getattr(job, "raw_data", None) or {}).get("opportunity_assessment") or {})
        ) or {}
        days = assessment.get("estimated_calendar_days")
        if days is None:
            days = payload.get("duration_days")
        return f"Бюджет: {budget}; срок: {format_estimated_days(days)}"
    price = payload.get("offer_price")
    currency = payload.get("currency") or "RUB"
    price_label = f"{price} {currency}" if price is not None else "не определена"
    return f"Цена: {price_label}; срок: {format_estimated_days(payload.get('duration_days'))}"
