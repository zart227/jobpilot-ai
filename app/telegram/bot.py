import asyncio
import html
import uuid
from typing import Any

import structlog
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import CallbackQuery, Message
from redis.asyncio import Redis
from sqlalchemy import select

from app.agents.edit_proposal_agent import EditProposalAgent
from app.agents.graph import compile_jobpilot_graph
from app.config import get_settings
from app.logging_setup import configure_application_logging

configure_application_logging()
from app.db.models import Job, NotificationOutbox, Proposal, SendAttempt, TelegramPending
from app.db.session import AsyncSessionLocal
from app.llm.errors import LLMServiceError, format_llm_error_message
from app.services.approval_snapshot import (
    capture_proposal_card,
    proposal_card_is_current,
    proposal_card_payload,
    record_proposal_approval,
)
from app.services.dev_agent_service import (
    DevAgentConfigurationError,
    DevAgentService,
    create_cursor_client,
    resolve_agent_workspace,
)
from app.services.edit_preference_service import EditPreferenceService
from app.services.fl_ru_browser import is_fl_ru_order_closed_error
from app.services.job_pipeline import JobPipelineService
from app.services.kwork_browser import is_kwork_connects_limit_error, is_kwork_order_closed_error
from app.services.kwork_pause import (
    blocks_kwork_operator_send,
    format_connects_balance_line,
    format_kwork_connects_status_line,
    format_kwork_pause_reason,
    get_kwork_connects_status_summary,
    get_kwork_pause_reason,
    is_kwork_paused,
    load_pause_state,
)
from app.services.notification_outbox import deliver_notification_outbox, enqueue_notification
from app.services.proposal_sender import ProposalSender
from app.services.reward_system import RewardSystem
from app.services.send_attempt_service import delivery_blocks_mutation
from app.services.submission_policy import pending_snapshot_is_edit_existing
from app.services.upwork_browser import (
    format_upwork_invalid_field_lines,
    is_upwork_order_closed_error,
)
from app.services.weblancer_send import (
    WEBLANCER_ORDER_CLOSED_ERROR,
    is_weblancer_order_closed_error,
)
from app.telegram.access import (
    edit_preview_binding,
    edit_preview_matches_callback,
    pending_matches_callback,
)
from app.telegram.admin_middleware import TelegramAdminMiddleware
from app.telegram.commands import register_command_menu
from app.telegram.dev_agent_handlers import register_dev_agent_handlers
from app.telegram.full_review import send_full_review
from app.telegram.inbox_handlers import register_inbox_handlers
from app.telegram.keyboards import edit_preview_keyboard, send_retry_keyboard
from app.telegram.review_handlers import register_review_handlers
from app.utils.delivery_errors import (
    SEND_ATTEMPT_BLOCK_REASONS,
    format_proposal_send_block_message,
    humanize_kwork_browser_error,
    humanize_upwork_browser_error,
)
from app.utils.formatting import (
    KWORK_MAX_OFFER_CHARS,
    extract_site_order_id,
    format_budget,
    format_offer_price,
    resolve_kwork_offer_price,
    sanitize_proposal_text,
)
from app.utils.proposal_review_text import proposal_task_summary, proposal_terms_line
from app.utils.proxy import create_telegram_bot

logger = structlog.get_logger(__name__)


class EditProposalState(StatesGroup):
    waiting_for_instruction = State()
    reviewing = State()


def _resolve_order_id(
    job: Job | None = None,
    send_debug: dict[str, Any] | None = None,
) -> str | None:
    if job:
        return extract_site_order_id(
            external_id=job.external_id,
            url=job.url,
            platform=job.platform,
        )
    debug = send_debug or {}
    platform = debug.get("platform")
    if not platform and debug.get("job_url"):
        url = str(debug["job_url"])
        if "fl.ru" in url:
            platform = "fl_ru"
        elif "kwork.ru" in url:
            platform = "kwork"
    return extract_site_order_id(url=debug.get("job_url"), platform=platform)


def _order_id_html_line(job: Job | None) -> str:
    order_id = _resolve_order_id(job=job)
    if not order_id:
        return ""
    return f"<b>№ заказа:</b> {html.escape(order_id)}\n"


def _platform_display_name(platform: str | None) -> str:
    from app.telegram.review_sent_mark import platform_label

    return platform_label(platform)


def _send_progress_answer(platform: str | None) -> str:
    return f"⏳ Отправляю на {_platform_display_name(platform)}..."


def _resolve_send_platform(
    job: Job | None,
    send_debug: dict[str, Any] | None = None,
    send_error: str | None = None,
) -> str | None:
    platform = (job.platform if job else None) or (send_debug or {}).get("platform")
    if platform:
        return platform
    url = (job.url if job else None) or (send_debug or {}).get("job_url")
    if url:
        url_s = str(url)
        if "fl.ru" in url_s:
            return "fl_ru"
        if "weblancer.net" in url_s:
            return "weblancer"
        if "kwork.ru" in url_s:
            return "kwork"
        if "upwork.com" in url_s:
            return "upwork"
    err = (send_error or "").lower()
    if "fl.ru" in err or "fl_ru" in err:
        return "fl_ru"
    return None


def format_platform_success_message(
    platform: str | None,
    send_debug: dict[str, Any] | None,
    *,
    edited: bool = False,
    job: Job | None = None,
) -> str:
    label = _platform_display_name(platform or (job.platform if job else None))
    action = (send_debug or {}).get("offer_action")
    if action == "updated" or edited:
        base = f"✅ JobPilot AI: отредактированный отклик обновлён на {label}."
    else:
        base = f"✅ JobPilot AI: отклик отправлен на {label}."

    order_id = _resolve_order_id(job=job, send_debug=send_debug)
    lines = [base]
    if order_id:
        lines.append(f"\n№ заказа: {order_id}")

    if (platform or (job.platform if job else None)) == "kwork":
        remaining = (send_debug or {}).get("connects_remaining")
        total = (send_debug or {}).get("connects_total")
        replenish = (send_debug or {}).get("connects_replenish_text")
        if remaining is None and total is None:
            summary = get_kwork_connects_status_summary()
            if summary:
                lines.append(f"\n{summary}.")
        else:
            paused_until = None
            if replenish is None:
                state = load_pause_state()
                if state:
                    replenish = state.replenish_text
                    paused_until = state.paused_until
            balance = format_kwork_connects_status_line(
                int(remaining) if remaining is not None else None,
                int(total) if total is not None else None,
                replenish_text=str(replenish) if replenish else None,
                paused_until=paused_until,
            )
            if balance:
                lines.append(f"\n{balance}.")
    elif (platform or (job.platform if job else None)) == "upwork":
        remaining = (send_debug or {}).get("connects_remaining")
        if remaining is None:
            from app.services.upwork_connects import load_upwork_connects_remaining

            remaining = load_upwork_connects_remaining()
        if remaining is not None:
            balance = format_connects_balance_line(int(remaining))
            if balance:
                lines.append(f"\n{balance}.")

    return "".join(lines)


def format_kwork_success_message(
    send_debug: dict[str, Any] | None,
    *,
    edited: bool = False,
    job: Job | None = None,
) -> str:
    return format_platform_success_message("kwork", send_debug, edited=edited, job=job)


def _order_id_plain_suffix(order_id: str | None) -> str:
    if not order_id:
        return ""
    return f"\n№ заказа: {order_id}"


def format_edit_preview(content: str, instruction: str, order_id: str | None = None) -> str:
    preview = content
    order_line = ""
    if order_id:
        order_line = f"<b>№ заказа:</b> {html.escape(order_id)}\n"
    return (
        "<b>Отредактированный отклик</b>\n\n"
        f"{order_line}"
        f"<b>Ваша правка:</b> {html.escape(instruction)}\n\n"
        f"{html.escape(preview)}"
    )


def format_job_description_messages(job: Job) -> list[str]:
    header_lines = [f"<b>Задание:</b> {html.escape(job.title)}"]
    order_id_line = _order_id_html_line(job).rstrip("\n")
    if order_id_line:
        header_lines.append(order_id_line)
    if job.url:
        header_lines.append(f'<a href="{job.url}">Открыть на {html.escape(job.platform)}</a>')
    header = "\n".join(header_lines) + "\n\n<b>Описание:</b>\n\n"

    desc = html.escape(sanitize_proposal_text(job.description))
    skills = ""
    if job.skills:
        skills = "\n\n<b>Навыки:</b> " + ", ".join(html.escape(skill) for skill in job.skills[:15])

    full = header + desc + skills
    if len(full) <= 4096:
        return [full]

    messages: list[str] = []
    first_limit = 4096 - len(header)
    messages.append(header + desc[:first_limit])
    offset = first_limit
    while offset < len(desc):
        messages.append(desc[offset : offset + 4096])
        offset += 4096

    if skills:
        last = messages[-1]
        if len(last) + len(skills) <= 4096:
            messages[-1] = last + skills
        else:
            messages.append(skills.lstrip("\n"))
    return messages


def format_job_alert(job: Job, proposal: Proposal, score: int | None) -> str:
    settings = get_settings()
    budget = format_budget(
        float(job.budget_min) if job.budget_min else None,
        float(job.budget_max) if job.budget_max else None,
        job.budget_currency or "RUB",
        job.platform,
    )

    offer_line = ""
    if job.platform == "kwork":
        assessment = (job.raw_data or {}).get("opportunity_assessment") or {}
        offer_value = resolve_kwork_offer_price(
            float(job.budget_min) if job.budget_min else None,
            float(job.budget_max) if job.budget_max else None,
            assessment,
            settings.kwork_offer_discount_percent,
        )
        offer = (
            f"{offer_value:,}".replace(",", " ") + " ₽"
            if type(offer_value) is int
            else format_offer_price(
                float(job.budget_min) if job.budget_min else None,
                float(job.budget_max) if job.budget_max else None,
                job.budget_currency or "RUB",
                settings.kwork_offer_discount_percent,
            )
        )
        if offer:
            offer_line = f"<b>Предлагаем:</b> {html.escape(offer)}\n"

    connects_line = ""
    if job.platform == "upwork":
        connects_required = (job.raw_data or {}).get("connects_required")
        if type(connects_required) is int and connects_required > 0:
            connects_line = f"<b>Коннекты:</b> {connects_required}\n"
        else:
            connects_line = "<b>Коннекты:</b> не указаны\n"
    elif job.platform == "kwork":
        connects_line = "<b>Коннекты:</b> 1\n"

    preview = sanitize_proposal_text(proposal.content[:800])
    if len(proposal.content) > 800:
        preview += "..."

    order_id_line = _order_id_html_line(job)

    buyer_line = ""
    if job.client_id:
        client = job.client
        if client:
            paid = (client.metadata_ or {}).get("completed_paid_orders")
            rating = client.rating
            parts = []
            if rating is not None:
                parts.append(f"рейтинг {rating}")
            if paid is not None:
                paid_label = (
                    "наймов"
                    if job.platform == "upwork"
                    else "оплаченных заказов (источник: профиль Kwork)"
                )
                parts.append(f"{paid_label}: {paid}")
            projects = (client.metadata_ or {}).get("projects_posted")
            hire_percent = (client.metadata_ or {}).get("hire_percent")
            if projects is not None:
                projects_label = (
                    "размещено заказов" if job.platform == "upwork" else "размещено проектов"
                )
                parts.append(f"{projects_label}: {projects}")
            if hire_percent is not None:
                hire_label = "процент найма" if job.platform == "upwork" else "нанято"
                parts.append(f"{hire_label}: {hire_percent}%")
            if job.platform == "upwork":
                total_spent = (client.metadata_ or {}).get("total_spent_usd")
                if total_spent is not None:
                    parts.append(f"потрачено: ${float(total_spent):g}")
            if parts:
                buyer_line = f"<b>Заказчик:</b> {html.escape(', '.join(parts))}\n"

    breakdown_line = ""
    assessment = (job.raw_data or {}).get("opportunity_assessment") or {}
    task_summary = str(assessment.get("task_summary_ru") or "").strip()
    summary_line = (
        f"<b>Суть задачи:</b> {html.escape(task_summary)}\n" if task_summary else ""
    )
    if assessment.get("estimated_hours") is not None:
        breakdown_line += f"<b>Оценка времени ИИ:</b> {html.escape(str(assessment['estimated_hours']))} ч; сложность: {html.escape(str(assessment.get('complexity') or 'не указана'))}\n"
    breakdown = job.score_breakdown or {}
    if isinstance(breakdown, dict) and breakdown:
        items = ", ".join(f"{html.escape(str(k))}={v}" for k, v in breakdown.items())
        breakdown_line += f"<b>Оценка по критериям:</b> {items}\n"

    return (
        f"<b>JobPilot AI Alert</b>\n\n"
        f"<b>New job found:</b>\n\n"
        f"<b>Title:</b> {html.escape(job.title)}\n"
        f"{summary_line}"
        f"{order_id_line}"
        f"<b>Platform:</b> {html.escape(job.platform)}\n"
        f"<b>Budget:</b> {html.escape(budget)}\n"
        f"{offer_line}"
        f"{connects_line}"
        f"{buyer_line}"
        f"<b>Score:</b> {score or 0}/100\n"
        f"{breakdown_line}\n"
        f"<b>Proposal preview:</b>\n\n"
        f"{html.escape(preview)}"
    )


def _send_outcome_is_order_closed(
    send_error: str | None,
    send_debug: dict[str, Any] | None,
) -> bool:
    if (
        is_kwork_order_closed_error(send_error)
        or is_fl_ru_order_closed_error(send_error)
        or is_weblancer_order_closed_error(send_error)
        or is_upwork_order_closed_error(send_error)
    ):
        return True
    if not send_debug:
        return False
    if send_debug.get("error_label") == "order_closed":
        return True
    reason = send_debug.get("reason")
    return (
        is_kwork_order_closed_error(reason)
        or is_fl_ru_order_closed_error(reason)
        or is_weblancer_order_closed_error(reason)
        or is_upwork_order_closed_error(reason)
    )


def format_kwork_order_closed_message(
    job: Job | None,
    send_error: str | None = None,
    send_debug: dict[str, Any] | None = None,
) -> str:
    parts = [
        "🚫 <b>Заказ на Kwork уже закрыт</b> — исполнитель выбран, отклик отправить нельзя.",
    ]
    title = (job.title if job else None) or (send_debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")
    order_id = _resolve_order_id(job=job, send_debug=send_debug)
    if order_id:
        parts.append(f"\n<b>№ заказа:</b> {html.escape(order_id)}")
    job_url = (job.url if job else None) or (send_debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на Kwork</a>')
    parts.append(
        "\n\n<b>Что делать:</b> нажмите SKIP на карточке отклика. "
        "Повторная отправка не сработает — это не ошибка сессии и не сеть."
    )
    if send_error and not is_kwork_order_closed_error(send_error):
        parts.append(f"\n\n<b>Детали:</b> {html.escape(send_error)}")
    return "".join(parts)


def format_fl_ru_order_closed_message(
    job: Job | None,
    send_error: str | None = None,
    send_debug: dict[str, Any] | None = None,
) -> str:
    parts = [
        "🚫 <b>Заказ на FL.ru уже закрыт</b> — отклики не принимаются.",
    ]
    title = (job.title if job else None) or (send_debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")
    order_id = _resolve_order_id(job=job, send_debug=send_debug)
    if order_id:
        parts.append(f"\n<b>№ заказа:</b> {html.escape(order_id)}")
    job_url = (job.url if job else None) or (send_debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на FL.ru</a>')
    parts.append(
        "\n\n<b>Что делать:</b> нажмите SKIP на карточке. "
        "Повторная отправка не сработает — заказ уже неактивен на бирже."
    )
    if send_error and not is_fl_ru_order_closed_error(send_error):
        parts.append(f"\n\n<b>Детали:</b> {html.escape(send_error)}")
    return "".join(parts)


def format_kwork_skipped_message(
    job: Job | None,
    reason: str | None = None,
    send_debug: dict[str, Any] | None = None,
) -> str:
    parts = ["⏭ JobPilot AI: заказ пропущен на Kwork."]

    title = (job.title if job else None) or (send_debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")

    order_id = _resolve_order_id(job=job, send_debug=send_debug)
    if order_id:
        parts.append(f"\n<b>№ заказа:</b> {html.escape(order_id)}")

    job_url = (job.url if job else None) or (send_debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на Kwork</a>')

    if reason:
        parts.append(f"\n\n<b>Причина:</b> {html.escape(reason)}")
    if job is not None:
        context = format_job_decision_context(job)
        if context:
            parts.append(f"\n\n{context.rstrip()}")
    return "".join(parts)


def format_job_decision_context(job: Job, *, max_audit: int = 3) -> str:
    """Rejection reasons and recent decision audit for operator visibility (C112)."""
    lines: list[str] = []
    if job.relevance_reason:
        lines.append(f"<b>Отказ/фильтр:</b> {html.escape(job.relevance_reason)}")
    audit = (job.raw_data or {}).get("decision_audit") or []
    if audit:
        tail = audit[-max_audit:]
        chunks = [
            f"{html.escape(str(entry.get('action') or ''))}: "
            f"{html.escape(str(entry.get('reason') or '')[:160])}"
            for entry in tail
        ]
        lines.append(f"<b>Журнал решений:</b> {'; '.join(chunks)}")
    if job.client_id and job.client:
        buyer_id = job.client.external_id
        if buyer_id:
            lines.append(
                f"<b>Buyer ID (Kwork):</b> {html.escape(str(buyer_id))}"
            )
    return "\n".join(lines) + ("\n" if lines else "")


def format_kwork_paused_message(job: Job | None = None) -> str:
    parts = ["⏸ JobPilot AI: Kwork на паузе."]
    title = job.title if job else None
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")
    parts.append(f"\n\n{html.escape(get_kwork_pause_reason() or format_kwork_pause_reason())}")
    parts.append(
        "\n\nОдобренные отклики сохранены — отправка возобновится автоматически после даты в настройке."
    )
    return "".join(parts)


def format_kwork_connects_limit_message(
    job: Job | None,
    reason: str | None = None,
    send_debug: dict[str, Any] | None = None,
) -> str:
    parts = ["🛑 JobPilot AI: лимит коннектов на Kwork исчерпан."]

    title = (job.title if job else None) or (send_debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")

    order_id = _resolve_order_id(job=job, send_debug=send_debug)
    if order_id:
        parts.append(f"\n<b>№ заказа:</b> {html.escape(order_id)}")

    job_url = (job.url if job else None) or (send_debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на Kwork</a>')

    if reason:
        parts.append(f"\n\n<b>Причина:</b> {html.escape(reason)}")

    parts.append(
        "\n\n<b>Что это значит:</b> на Бирже Kwork 1 отклик = 1 коннект. "
        "Когда месячный лимит закончился, новые отклики не отправляются."
    )
    parts.append("\n<b>Когда снова можно:</b> коннекты пополняются автоматически каждые 30 дней.")
    if reason and "до " in reason.lower():
        parts.append(f" {html.escape(reason.split('до ', 1)[1])}.")
    else:
        parts.append(" Точную дату смотрите в личном кабинете Kwork → раздел «Коннекты».")

    summary = None
    state = load_pause_state()
    if state and state.connects_remaining is not None:
        summary = format_kwork_connects_status_line(
            state.connects_remaining,
            state.connects_total,
            replenish_text=state.replenish_text,
            paused_until=state.paused_until,
        )
    elif send_debug:
        remaining = send_debug.get("connects_remaining")
        if remaining is not None:
            summary = format_kwork_connects_status_line(
                int(remaining),
                send_debug.get("connects_total"),
                replenish_text=send_debug.get("connects_replenish_text"),
            )
    if summary:
        parts.append(f"\n\n<b>Сейчас на Kwork:</b> {html.escape(summary)}.")

    parts.append("\n\nОтклик остаётся в статусе «одобрен» — его можно отправить после пополнения.")
    return "".join(parts)


async def _latest_proposal_send_context(
    session,
    proposal_id: uuid.UUID,
) -> tuple[str | None, dict[str, Any] | None]:
    attempt = await session.scalar(
        select(SendAttempt)
        .where(SendAttempt.proposal_id == proposal_id)
        .order_by(SendAttempt.created_at.desc())
        .limit(1)
    )
    if not attempt:
        return None, None
    debug = dict(attempt.platform_response or {})
    if attempt.last_error:
        debug.setdefault("reason", attempt.last_error)
    return attempt.last_error, debug


def _pending_allows_send_retry(pending: TelegramPending) -> bool:
    return pending.status in ("approved", "edited")


async def _mark_successful_review(
    callback: CallbackQuery,
    pending_id: str,
    send_debug: dict[str, Any] | None,
    *,
    messages: list[tuple[int, str]] | None = None,
    edited: bool = False,
    line: str | None = None,
    skipped: bool = False,
) -> None:
    """Append the emoji status line to every bubble of this review pack."""
    from sqlalchemy.exc import SQLAlchemyError

    from app.telegram.review_sent_mark import mark_chat_messages, resolve_review_mark

    message = callback.message
    if message is None or callback.bot is None:
        return
    try:
        pending_uuid = uuid.UUID(pending_id)
        simulated, label, stored = await resolve_review_mark(pending_uuid, send_debug)
    except (ValueError, SQLAlchemyError) as exc:
        logger.warning(
            "review sent mark lookup failed",
            pending_id=pending_id,
            error=str(exc)[:200],
        )
        return
    if not edited and (send_debug or {}).get("offer_action") == "updated":
        edited = True
    if skipped:
        from app.telegram.review_sent_mark import skipped_mark_line

        line = skipped_mark_line(label)
    pack = messages
    if not pack and stored and any(mid == message.message_id for mid, _ in stored):
        pack = stored
    if not pack and message.text:
        pack = [(message.message_id, message.text)]
    if not pack:
        return
    await mark_chat_messages(
        callback.bot,
        message.chat.id,
        pack,
        simulated=simulated,
        platform_label=label,
        edited=edited,
        line=line,
    )


def _review_failure_mark_line(
    job: Job | None,
    send_error: str | None,
    send_debug: dict[str, Any] | None,
) -> str:
    from app.telegram.review_sent_mark import closed_mark_line, failed_mark_line

    label = _platform_display_name(_resolve_send_platform(job, send_debug, send_error))
    if _send_outcome_is_order_closed(send_error, send_debug):
        return closed_mark_line(label)
    return failed_mark_line(label)


def format_send_outcome_message(
    job: Job | None,
    *,
    success: bool,
    send_error: str | None = None,
    send_debug: dict[str, Any] | None = None,
    edited: bool = False,
) -> str:
    platform = _resolve_send_platform(job, send_debug, send_error)
    if success:
        return format_platform_success_message(platform, send_debug, edited=edited, job=job)
    if _send_outcome_is_order_closed(send_error, send_debug):
        if platform == "fl_ru":
            return format_fl_ru_order_closed_message(job, send_error, send_debug)
        if platform == "weblancer":
            return format_weblancer_order_closed_message(job, send_error, send_debug)
        if platform == "upwork":
            return format_upwork_order_closed_message(job, send_error, send_debug)
        return format_kwork_order_closed_message(job, send_error, send_debug)
    if platform == "fl_ru":
        return format_fl_ru_failure_message(job, send_error, send_debug)
    if platform == "weblancer":
        return format_weblancer_failure_message(job, send_error, send_debug)
    if platform == "upwork":
        return format_upwork_failure_message(job, send_error, send_debug)
    if is_kwork_connects_limit_error(send_error):
        return format_kwork_connects_limit_message(job, send_error, send_debug)
    if is_kwork_paused() and job and job.platform == "kwork":
        return format_kwork_paused_message(job)
    return format_kwork_failure_message(job, send_error, send_debug)


def format_weblancer_order_closed_message(
    job: Job | None,
    send_error: str | None = None,
    send_debug: dict[str, Any] | None = None,
) -> str:
    parts = [
        "🚫 <b>Заказ на Weblancer уже закрыт</b> — заявку подать нельзя.",
    ]
    title = (job.title if job else None) or (send_debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")
    order_id_line = _order_id_html_line(job).rstrip("\n")
    if order_id_line:
        parts.append(f"\n{order_id_line}")
    job_url = (job.url if job else None) or (send_debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на Weblancer</a>')
    parts.append(
        "\n\n<b>Что делать:</b> нажмите SKIP на карточке. "
        "Повторная отправка не сработает."
    )
    err = send_error or WEBLANCER_ORDER_CLOSED_ERROR
    if err and not is_weblancer_order_closed_error(err):
        parts.append(f"\n\n<b>Детали:</b> {html.escape(err)}")
    return "".join(parts)


def format_weblancer_failure_message(
    job: Job | None,
    send_error: str | None,
    debug: dict[str, Any] | None,
) -> str:
    label = _platform_display_name("weblancer")
    parts = [f"❌ JobPilot AI: не удалось отправить отклик на {label}."]

    title = (job.title if job else None) or (debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")

    order_id_line = _order_id_html_line(job).rstrip("\n")
    if order_id_line:
        parts.append(f"\n{order_id_line}")

    job_url = (job.url if job else None) or (debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на {html.escape(label)}</a>')

    if send_error:
        parts.append(f"\n\n<b>Причина:</b> {html.escape(send_error)}")

    error_label = (debug or {}).get("error_label")
    if error_label in ("login_failed", "cloudflare_blocked"):
        parts.append(
            "\n\n<b>Что делать:</b>\n"
            "1. bash scripts/setup_weblancer_session.sh — войдите в аккаунт фрилансера, не гостя\n"
            "2. Docker: docker compose --profile flaresolverr up -d flaresolverr\n"
            "3. Проверка: python scripts/export_weblancer_session.py"
        )
    elif error_label == "weblancer_tariff_required":
        parts.append(
            "\n\n<b>Что делать:</b> в личном кабинете Weblancer оформите тариф / оплатите комиссию, "
            "затем повторите отправку."
        )
    elif error_label == "platform_sender_missing":
        parts.append(
            "\n\n<b>Что делать:</b> обновите бот (docker compose up -d --build telegram-bot)."
        )
    else:
        parts.append(
            "\n\n<b>Что делать:</b>\n"
            "1. Откройте заказ по ссылке и отправьте заявку вручную\n"
            "2. Логи: docker compose logs telegram-bot celery-worker --tail=80"
        )

    text = "".join(parts)
    return text[:4093] + "..." if len(text) > 4096 else text


def format_fl_ru_failure_message(
    job: Job | None,
    send_error: str | None,
    debug: dict[str, Any] | None,
) -> str:
    label = _platform_display_name("fl_ru")
    parts = [f"❌ JobPilot AI: не удалось отправить отклик на {label}."]

    title = (job.title if job else None) or (debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")

    order_id_line = _order_id_html_line(job).rstrip("\n")
    if not order_id_line and debug and debug.get("job_url"):
        order_id = extract_site_order_id(url=debug["job_url"], platform="fl_ru")
        if order_id:
            order_id_line = f"<b>№ заказа:</b> {html.escape(order_id)}"
    if order_id_line:
        parts.append(f"\n{order_id_line}")

    job_url = (job.url if job else None) or (debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на FL.ru</a>')

    if send_error:
        parts.append(f"\n\n<b>Причина:</b> {html.escape(send_error)}")

    error_label = (debug or {}).get("error_label")
    if error_label == "fl_ru_paid_offers_required":
        parts.append(
            "\n\n<b>Что делать:</b>\n"
            "1. Купить пакет откликов: https://www.fl.ru/payed/\n"
            "2. Или брать только заказы с пометкой «для всех» (бесплатный отклик)\n"
            "3. Текст отклика можно вставить вручную по ссылке выше"
        )
    else:
        parts.append(
            "\n\n<b>Что делать:</b>\n"
            "1. Проверьте сессию — python scripts/export_fl_ru_session.py\n"
            "2. Откройте заказ и отправьте отклик вручную при необходимости\n"
            "3. Логи: docker compose logs telegram-bot --tail=50"
        )

    text = "".join(parts)
    return text[:4093] + "..." if len(text) > 4096 else text


def format_kwork_failure_message(
    job: Job | None,
    send_error: str | None,
    debug: dict[str, Any] | None,
) -> str:
    parts = ["❌ JobPilot AI: не удалось отправить отклик на Kwork."]

    title = (job.title if job else None) or (debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")

    order_id_line = _order_id_html_line(job).rstrip("\n")
    if not order_id_line and debug and debug.get("job_url"):
        platform = (job.platform if job else None) or debug.get("platform")
        if not platform and "fl.ru" in str(debug["job_url"]):
            platform = "fl_ru"
        elif not platform:
            platform = "kwork"
        order_id = extract_site_order_id(url=debug["job_url"], platform=platform)
        if order_id:
            order_id_line = f"<b>№ заказа:</b> {html.escape(order_id)}"
    if order_id_line:
        parts.append(f"\n{order_id_line}")

    job_url = (job.url if job else None) or (debug or {}).get("job_url")
    if job_url:
        link_label = _platform_display_name((job.platform if job else None) or "kwork")
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на {html.escape(link_label)}</a>')

    if send_error:
        display_error = send_error
        if send_error in SEND_ATTEMPT_BLOCK_REASONS:
            display_error = format_proposal_send_block_message(
                send_error,
                last_error=(debug or {}).get("reason"),
                debug=debug,
            )
        summary = humanize_kwork_browser_error(display_error)
        if summary and summary != display_error:
            parts.append(f"\n\n<b>Причина:</b> {html.escape(summary)}")
            if display_error != summary:
                parts.append(
                    f"\n<b>Технически:</b> <code>{html.escape(display_error[:900])}</code>"
                )
        else:
            parts.append(f"\n\n<b>Причина:</b> {html.escape(display_error)}")

    if (debug or {}).get("send_attempt_status") == "unknown_result":
        parts.append(
            "\n\n⚠️ <b>Неопределённый результат отправки</b> (статус unknown_result в БД). "
            "Перед повтором сверьте отклик на Kwork. Если отклика нет — нажмите «Повторить»."
        )

    if debug:
        content_length = debug.get("content_length")
        if content_length is not None:
            parts.append(
                f"\n\n<b>Длина текста:</b> {content_length} симв. "
                f"(рекомендуется ≤1200, лимит Kwork: {KWORK_MAX_OFFER_CHARS})"
            )
        offer_price = debug.get("offer_price")
        if offer_price:
            parts.append(f"\n<b>Цена в отклике:</b> {offer_price} ₽")
        content_file = debug.get("content_file")
        if content_file:
            parts.append(f"\n\n<b>Текст отклика:</b> <code>{html.escape(str(content_file))}</code>")
        debug_file = debug.get("debug_file")
        screenshot = debug.get("screenshot")
        if debug_file or screenshot:
            parts.append("\n\n<b>Дебаг:</b>")
            if debug_file:
                parts.append(f"\nJSON: <code>{html.escape(str(debug_file))}</code>")
            if screenshot:
                parts.append(f"\nСкрин: <code>{html.escape(str(screenshot))}</code>")

    text = "".join(parts)
    if len(text) > 4096:
        return text[:4093] + "..."
    return text


def format_upwork_order_closed_message(
    job: Job | None,
    send_error: str | None = None,
    send_debug: dict[str, Any] | None = None,
) -> str:
    parts = [
        "🚫 <b>Заказ на Upwork уже закрыт</b> — отклик отправить нельзя.",
    ]
    title = (job.title if job else None) or (send_debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")
    order_id = _resolve_order_id(job=job, send_debug=send_debug)
    if order_id:
        parts.append(f"\n<b>№ заказа:</b> {html.escape(order_id)}")
    job_url = (job.url if job else None) or (send_debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на Upwork</a>')
    parts.append(
        "\n\n<b>Что делать:</b> нажмите SKIP на карточке. "
        "Повторная отправка не сработает — заказ уже недоступен на Upwork."
    )
    if send_error and not is_upwork_order_closed_error(send_error):
        parts.append(f"\n\n<b>Детали:</b> {html.escape(send_error)}")
    return "".join(parts)


def format_upwork_failure_message(
    job: Job | None,
    send_error: str | None,
    debug: dict[str, Any] | None,
) -> str:
    label = _platform_display_name("upwork")
    parts = [f"❌ JobPilot AI: не удалось отправить отклик на {label}."]

    title = (job.title if job else None) or (debug or {}).get("job_title")
    if title:
        parts.append(f"\n\n<b>Задание:</b> {html.escape(title)}")

    order_id_line = _order_id_html_line(job).rstrip("\n")
    if not order_id_line and debug and debug.get("job_url"):
        platform = (job.platform if job else None) or debug.get("platform") or "upwork"
        order_id = extract_site_order_id(url=debug["job_url"], platform=platform)
        if order_id:
            order_id_line = f"<b>№ заказа:</b> {html.escape(order_id)}"
    if order_id_line:
        parts.append(f"\n{order_id_line}")

    job_url = (job.url if job else None) or (debug or {}).get("job_url")
    if job_url:
        parts.append(f'\n<a href="{html.escape(job_url)}">Открыть на {html.escape(label)}</a>')

    if send_error:
        display_error = send_error
        if send_error in SEND_ATTEMPT_BLOCK_REASONS:
            display_error = format_proposal_send_block_message(
                send_error,
                last_error=(debug or {}).get("reason"),
                debug=debug,
                platform="upwork",
            )
        parts.append(f"\n\n<b>Причина:</b> {html.escape(display_error)}")

    if (debug or {}).get("send_attempt_status") == "unknown_result":
        parts.append(
            "\n\n⚠️ <b>Неопределённый результат отправки</b> (статус unknown_result в БД). "
            "Перед повтором сверьте отклик на Upwork в разделе «Мои предложения». "
            "Если отклика нет — нажмите «Повторить»."
        )

    if debug:
        validation_errors = debug.get("validation_errors")
        if validation_errors:
            errors_text = "; ".join(
                str(item).strip() for item in validation_errors if str(item).strip()
            )
            if errors_text:
                parts.append(
                    f"\n\n<b>Ответ формы Upwork:</b> {html.escape(errors_text[:600])}"
                )
        field_lines = format_upwork_invalid_field_lines(debug.get("invalid_fields"))
        if field_lines:
            rendered = "\n".join(html.escape(line) for line in field_lines)
            parts.append(f"\n\n<b>Поля формы:</b>\n{rendered}")
        steps = debug.get("steps")
        if steps:
            step_lines = "\n".join(
                f"{index}. {html.escape(str(step))}" for index, step in enumerate(steps, 1)
            )
            parts.append(f"\n\n<b>Шаги до ошибки:</b>\n{step_lines}")
        debug_file = debug.get("debug_file")
        screenshot = debug.get("screenshot")
        if debug_file or screenshot:
            parts.append("\n\n<b>Дебаг:</b>")
            if debug_file:
                parts.append(f"\nJSON: <code>{html.escape(str(debug_file))}</code>")
            if screenshot:
                parts.append(f"\nСкрин: <code>{html.escape(str(screenshot))}</code>")

    raw_error = " ".join(
        str(part)
        for part in (
            send_error,
            (debug or {}).get("reason"),
            (debug or {}).get("last_error"),
        )
        if part
    )
    if humanize_upwork_browser_error(raw_error):
        parts.append(
            "\n\n<b>Что делать:</b>\n"
            "1. Запустите Chrome: <code>.\\scripts\\start_upwork_chrome.ps1</code>\n"
            "2. Когда пауза кончится, нажмите «Повторить»\n\n"
            "Логи: docker compose logs telegram-bot --tail=50"
        )
    else:
        parts.append(
            "\n\n<b>Что делать:</b>\n"
            "1. Проверьте, ушёл ли отклик в Upwork → раздел «Мои предложения»\n"
            "2. Если сессия устарела — python scripts/export_upwork_session.py\n"
            "3. Если отклика нет — нажмите «Повторить» на карточке\n\n"
            "Логи: docker compose logs telegram-bot --tail=50"
        )
    text = "".join(parts)
    if len(text) > 4096:
        return text[:4093] + "..."
    return text


async def queue_proposal_review(session, job: Job, proposal: Proposal, target_chat: int) -> uuid.UUID:
    """Persist one review request inside the caller's business transaction."""
    if not target_chat or proposal.job_id != job.id:
        raise ValueError("A valid review destination and matching proposal are required")
    key = f"proposal_approval:{proposal.id}:v{proposal.version}"
    existing = await session.scalar(select(NotificationOutbox).where(NotificationOutbox.idempotency_key == key))
    if existing:
        return existing.reference_id
    # Legacy presentations may already have been delivered; never silently replace them.
    legacy_pending = await session.scalar(
        select(TelegramPending.id).where(TelegramPending.proposal_id == proposal.id).limit(1)
    )
    if legacy_pending:
        return legacy_pending
    await session.refresh(job, attribute_names=["client"])
    text = format_job_alert(job, proposal, job.score)
    if len(text) > 3800:
        text = text[:3797] + "..."
    pending = TelegramPending(job_id=job.id, proposal_id=proposal.id, chat_id=target_chat, status="pending")
    session.add(pending)
    await session.flush()
    snapshot = await capture_proposal_card(session, pending.id, job, proposal)
    if job.platform == "kwork":
        price = snapshot.payload["offer_price"]
        text += f"\n\nПараметры карточки: цена {price if price is not None else 'не определена'} RUB; срок {snapshot.payload['duration_days']} дн."
    summary = proposal_task_summary(job)
    heading_lines = [f"Отклик: {job.title[:300]}"]
    if job.url:
        heading_lines.append(job.url)
    if summary:
        heading_lines.append(f"Суть задачи: {summary[:500]}")
    heading_lines.append(f"Версия: {proposal.version}; оценка: {job.score}")
    heading_lines.append(proposal_terms_line(job, snapshot.payload))
    await enqueue_notification(
        kind="proposal_approval", idempotency_key=key, chat_id=target_chat,
        payload={
            "pending_id": str(pending.id), "job_id": str(job.id), "proposal_id": str(proposal.id),
            "platform": job.platform,
            "alert_text": text, "review_format": "full_text_v1",
            "review_content": snapshot.payload["content"],
            "review_heading": "\n".join(heading_lines),
        }, reference_type="telegram_pending", reference_id=pending.id, session=session,
    )
    return pending.id


async def notify_new_proposal(
    bot: Bot,
    job_id: uuid.UUID,
    proposal_id: uuid.UUID,
    chat_id: int | None = None,
) -> int | None:
    settings = get_settings()
    target_chat = chat_id or int(settings.telegram_admin_chat_id)
    from sqlalchemy.orm import selectinload

    async with AsyncSessionLocal() as session:
        job = await session.get(Job, job_id, options=[selectinload(Job.client)])
        if job:
            await session.refresh(job, with_for_update=True)
        proposal = await session.scalar(select(Proposal).where(Proposal.id == proposal_id).with_for_update())
        if not job or not proposal or proposal.job_id != job.id:
            return None
        if job.platform == "kwork" and is_kwork_paused():
            logger.info("JobPilot AI skip new proposal notification while Kwork paused", job_id=str(job_id))
            return None
        await queue_proposal_review(session, job, proposal, target_chat)
        await session.commit()

    delivery = await deliver_notification_outbox(settings, bot=bot, limit=5)
    if delivery.get("delivered"):
        async with AsyncSessionLocal() as session:
            pending = await session.execute(
                select(TelegramPending)
                .where(
                    TelegramPending.job_id == job_id,
                    TelegramPending.proposal_id == proposal_id,
                )
                .order_by(TelegramPending.created_at.desc())
                .limit(1)
            )
            row = pending.scalar_one_or_none()
            return row.message_id if row else None
    return None


def create_dispatcher(dev_agent: DevAgentService | None = None) -> Dispatcher:
    settings = get_settings()
    redis = Redis.from_url(settings.redis_url)
    storage = RedisStorage(redis=redis)
    dp = Dispatcher(storage=storage)
    dp.update.middleware(TelegramAdminMiddleware())
    register_review_handlers(dp)
    bot = create_telegram_bot(settings.telegram_bot_token, settings)

    dev_router = Router()
    register_dev_agent_handlers(dev_router, dev_agent)
    dp.include_router(dev_router)

    inbox_router = Router()
    register_inbox_handlers(inbox_router)
    dp.include_router(inbox_router)

    @dp.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        dev_hint = ""
        if dev_agent and dev_agent.enabled:
            dev_hint = "\n\n/dev — удалённый dev-агент (Cursor) для отладки и доработок."
        await message.answer(
            "👋 <b>JobPilot AI</b> is running.\n\n"
            "I will send you freelance job alerts with proposals.\n"
            "Use buttons: APPROVE | EDIT | SKIP | Задание\n\n"
            "EDIT: напишите инструкцию для LLM (например: «сделай короче»).\n"
            "Входящие от Kwork: ОТПРАВИТЬ | EDIT | SKIP."
            f"{dev_hint}",
            parse_mode=ParseMode.HTML,
        )

    @dp.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        from app.services.telegram_review_status import telegram_pending_status_breakdown

        async with AsyncSessionLocal() as session:
            total, review_ready, assessment_stale, other = await telegram_pending_status_breakdown(
                session
            )
        rewards = RewardSystem()
        total_rewards = await rewards.get_total_rewards()
        await message.answer(
            (
                "<b>JobPilot AI Status</b>\n\n"
                f"Pending Telegram cards: {total}\n"
                f"  — Review-ready (can APPROVE/send): {review_ready}\n"
                f"  — Blocked (assessment stale): {assessment_stale}\n"
                f"  — Other / stale queue: {other}\n"
                f"\nTotal rewards: {total_rewards}"
            ),
            parse_mode=ParseMode.HTML,
        )

    @dp.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        from app.services.ops_metrics import collect_ops_metrics
        from app.services.ops_stats_format import format_ops_stats_telegram

        async with AsyncSessionLocal() as session:
            ops = await collect_ops_metrics(session)
        await message.answer(
            format_ops_stats_telegram(ops),
            parse_mode=ParseMode.HTML,
        )

    @dp.callback_query(F.data.startswith("resend:"))
    async def handle_resend(callback: CallbackQuery) -> None:
        pending_id = callback.data.split(":", 1)[1]
        async with AsyncSessionLocal() as session:
            pending = await session.get(TelegramPending, uuid.UUID(pending_id))
            if not pending:
                await callback.answer("Request expired", show_alert=True)
                return
            if not pending_matches_callback(pending, callback):
                await callback.answer("Карточка устарела", show_alert=True)
                return
            if not _pending_allows_send_retry(pending):
                job = await session.get(Job, pending.job_id)
                send_error, send_debug = await _latest_proposal_send_context(
                    session, pending.proposal_id
                )
                if pending.status == "skipped" and _send_outcome_is_order_closed(
                    send_error, send_debug
                ):
                    try:
                        await callback.message.edit_reply_markup(reply_markup=None)
                    except Exception:
                        pass
                    closed_platform = _platform_display_name(
                        job.platform if job else (send_debug or {}).get("platform")
                    )
                    await callback.answer(
                        f"Заказ на {closed_platform} уже закрыт — повтор не имеет смысла",
                        show_alert=True,
                    )
                    await callback.message.answer(
                        format_send_outcome_message(
                            job,
                            success=False,
                            send_error=send_error,
                            send_debug=send_debug,
                        ),
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    )
                    await _mark_successful_review(
                        callback,
                        pending_id,
                        send_debug,
                        line=_review_failure_mark_line(job, send_error, send_debug),
                    )
                    return
                if pending.status == "skipped":
                    await callback.answer(
                        "Карточка уже пропущена (SKIP). Повторная отправка недоступна",
                        show_alert=True,
                    )
                elif pending.status == "pending":
                    await callback.answer("Сначала одобрите карточку", show_alert=True)
                else:
                    await callback.answer(
                        f"Карточка в статусе «{pending.status}» — нажмите SKIP или запросите новую",
                        show_alert=True,
                    )
                try:
                    await callback.message.edit_reply_markup(reply_markup=None)
                except Exception:
                    pass
                return
            job_id = str(pending.job_id)
            proposal_id = str(pending.proposal_id)
            approval_status = pending.status if pending.status == "edited" else "approved"
            job = await session.get(Job, pending.job_id)
            send_platform = job.platform if job else None

        try:
            await callback.answer(_send_progress_answer(send_platform))
        except Exception:
            pass

        success, send_error, send_debug = await _resume_pipeline(
            job_id, proposal_id, approval_status
        )
        async with AsyncSessionLocal() as session:
            job = await session.get(Job, uuid.UUID(job_id))
        await callback.message.answer(
            format_send_outcome_message(
                job,
                success=success,
                send_error=send_error,
                send_debug=send_debug,
            ),
            parse_mode="HTML" if not success else None,
            disable_web_page_preview=not success,
        )
        try:
            if success or _send_outcome_is_order_closed(send_error, send_debug):
                await callback.message.edit_reply_markup(reply_markup=None)
            else:
                async with AsyncSessionLocal() as session:
                    pending_row = await session.get(TelegramPending, uuid.UUID(pending_id))
                if pending_row and _pending_allows_send_retry(pending_row):
                    await callback.message.edit_reply_markup(
                        reply_markup=send_retry_keyboard(pending_id)
                    )
        except Exception:
            logger.warning("Failed to update retry keyboard", pending_id=pending_id)
        if success:
            await _mark_successful_review(callback, pending_id, send_debug)
        else:
            await _mark_successful_review(
                callback,
                pending_id,
                send_debug,
                line=_review_failure_mark_line(job, send_error, send_debug),
            )
            if not _send_outcome_is_order_closed(send_error, send_debug):
                try:
                    async with AsyncSessionLocal() as session:
                        pending_row = await session.get(TelegramPending, uuid.UUID(pending_id))
                    if pending_row and _pending_allows_send_retry(pending_row):
                        await callback.message.edit_reply_markup(
                            reply_markup=send_retry_keyboard(pending_id)
                        )
                except Exception:
                    logger.warning("Failed to restore send retry keyboard", pending_id=pending_id)

    @dp.callback_query(F.data.startswith("approve:"))
    async def handle_approve(callback: CallbackQuery) -> None:
        pending_id = callback.data.split(":", 1)[1]
        await _process_approval(callback, pending_id, "approved")

    @dp.callback_query(F.data.startswith("skip:"))
    async def handle_skip(callback: CallbackQuery) -> None:
        pending_id = callback.data.split(":", 1)[1]
        await _process_approval(callback, pending_id, "skipped")

    @dp.callback_query(F.data.startswith("view_job:"))
    async def handle_view_job(callback: CallbackQuery) -> None:
        pending_id = callback.data.split(":", 1)[1]
        async with AsyncSessionLocal() as session:
            pending = await session.get(TelegramPending, uuid.UUID(pending_id))
            if not pending:
                await callback.answer("Request expired", show_alert=True)
                return
            if not pending_matches_callback(pending, callback):
                await callback.answer("Карточка устарела", show_alert=True)
                return
            job = await session.get(Job, pending.job_id)
            if not job:
                await callback.answer("Job not found", show_alert=True)
                return

        for part in format_job_description_messages(job):
            await callback.message.answer(part, parse_mode=ParseMode.HTML)
        await callback.answer()

    @dp.callback_query(F.data.startswith("edit:"))
    async def handle_edit(callback: CallbackQuery, state: FSMContext) -> None:
        pending_id = callback.data.split(":", 1)[1]
        async with AsyncSessionLocal() as session:
            pending = await session.get(TelegramPending, uuid.UUID(pending_id))
            if not pending:
                await callback.answer("Request expired", show_alert=True)
                return
            if pending.status != "pending":
                await callback.answer("Already processed", show_alert=True)
                return
            if not pending_matches_callback(pending, callback):
                await callback.answer("Карточка устарела", show_alert=True)
                return
            job = await session.get(Job, pending.job_id)
            proposal = await session.get(Proposal, pending.proposal_id)
            if not proposal:
                await callback.answer("Proposal not found", show_alert=True)
                return
            if not await proposal_card_is_current(session, pending.id, job, proposal):
                await callback.answer("Карточка устарела — запросите новую", show_alert=True)
                return
            job_id = str(pending.job_id)
            proposal_id = str(pending.proposal_id)
            original_content = proposal.content
            review_parameters = proposal_card_payload(job, proposal)
            order_id = _resolve_order_id(job=job)

        await state.set_state(EditProposalState.waiting_for_instruction)
        await state.update_data(
            job_id=job_id,
            proposal_id=proposal_id,
            pending_id=pending_id,
            platform=job.platform if job else None,
            original_content=original_content,
            original_version=proposal.version,
            review_parameters=review_parameters,
            draft_content=original_content,
            edit_steps=[],
            order_id=order_id or "",
        )
        order_line = _order_id_html_line(job).rstrip("\n")
        if order_line:
            order_line = f"{order_line}\n"
        await callback.message.answer(
            "✏️ <b>Редактирование через LLM</b>\n\n"
            f"{order_line}"
            "Напишите, что изменить в отклике.\n"
            "Пример: <i>сделай короче, убери вопросы про сроки, добавь Next.js</i>",
            parse_mode=ParseMode.HTML,
        )
        await callback.answer()

    @dp.message(EditProposalState.waiting_for_instruction)
    async def receive_edit_instruction(message: Message, state: FSMContext) -> None:
        instruction = (message.text or "").strip()
        if not instruction:
            await message.answer("Напишите инструкцию для правки отклика.")
            return

        data = await state.get_data()
        review_parameters = data.get("review_parameters")
        if not isinstance(review_parameters, dict):
            await message.answer("Сессия устарела — откройте редактирование из новой карточки.")
            return
        job_id = data["job_id"]
        data["proposal_id"]
        pending_id = data["pending_id"]
        before = data.get("draft_content") or data.get("original_content", "")
        order_id = data.get("order_id") or None

        pipeline = JobPipelineService()
        job_state = await pipeline.job_to_state(uuid.UUID(job_id))
        job = job_state.get("job_data", {})
        if not order_id:
            order_id = extract_site_order_id(
                external_id=job.get("external_id"),
                url=job.get("url"),
                platform=job.get("platform"),
            )

        await message.answer(f"⏳ Применяю правки через LLM...{_order_id_plain_suffix(order_id)}")
        try:
            editor = EditProposalAgent()
            after = await editor.run(
                current_text=before,
                instruction=instruction,
                job=job,
            )
        except LLMServiceError as exc:
            logger.warning(
                "Edit proposal LLM failed",
                kind=exc.kind.value,
                error=exc.message,
                retryable=exc.retryable,
            )
            await message.answer(
                format_llm_error_message(exc, order_id),
                parse_mode=ParseMode.HTML,
            )
            return
        except Exception as exc:
            logger.error("Edit proposal unexpected error", error=str(exc))
            await message.answer(
                format_llm_error_message(exc, order_id),
                parse_mode=ParseMode.HTML,
            )
            return

        edit_steps = list(data.get("edit_steps") or [])
        edit_steps.append({"instruction": instruction, "before": before, "after": after})
        await state.update_data(
            draft_content=after,
            edit_steps=edit_steps,
            order_id=order_id or "",
            preview_message_id=None,
        )
        await state.set_state(EditProposalState.reviewing)

        summary = proposal_task_summary(job)
        summary_line = f"Суть задачи: {summary[:500]}\n" if summary else ""
        review_heading = (
            f"Отредактированный отклик • заказ {order_id or job_id}.\n"
            f"{summary_line}"
            f"{proposal_terms_line(job, review_parameters)}.\n"
            f"{review_parameters['url'] or ''}\n"
            f"Правка: {instruction[:1000]}"
        )
        review_message_ids: list[int] = []

        async def _send_preview(text, **kwargs):
            sent = await message.answer(text, **kwargs)
            review_message_ids.append(sent.message_id)
            return sent

        preview_message = await send_full_review(
            _send_preview,
            content=after,
            reference=pending_id,
            heading=review_heading,
            markup=edit_preview_keyboard(
                pending_id, platform=data.get("platform") or job.get("platform")
            ),
        )
        await state.update_data(
            review_message_ids=review_message_ids,
            review_heading=review_heading,
            **edit_preview_binding(preview_message, after),
        )

    @dp.callback_query(F.data.startswith("edit_more:"))
    async def handle_edit_more(callback: CallbackQuery, state: FSMContext) -> None:
        pending_id = callback.data.split(":", 1)[1]
        data = await state.get_data()
        if not edit_preview_matches_callback(
            data, callback, pending_id, data.get("draft_content") or ""
        ):
            await callback.answer("Сессия устарела", show_alert=True)
            return
        await state.update_data(preview_message_id=None)
        await state.set_state(EditProposalState.waiting_for_instruction)
        order_id = data.get("order_id") or None
        await callback.message.answer(
            f"✏️ Напишите следующую правку для отклика.{_order_id_plain_suffix(order_id)}"
        )
        await callback.answer()

    @dp.callback_query(F.data.startswith("edit_cancel:"))
    async def handle_edit_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        pending_id = callback.data.split(":", 1)[1]
        data = await state.get_data()
        if not edit_preview_matches_callback(
            data, callback, pending_id, data.get("draft_content") or ""
        ):
            await callback.answer("Сессия устарела", show_alert=True)
            return
        await state.clear()
        await callback.message.edit_reply_markup(reply_markup=None)
        order_id = data.get("order_id") or None
        await callback.message.answer(f"Редактирование отменено.{_order_id_plain_suffix(order_id)}")
        await callback.answer()

    @dp.callback_query(F.data.startswith("edit_send:"))
    async def handle_edit_send(callback: CallbackQuery, state: FSMContext) -> None:
        pending_id = callback.data.split(":", 1)[1]
        data = await state.get_data()
        if not edit_preview_matches_callback(
            data, callback, pending_id, data.get("draft_content") or ""
        ):
            await callback.answer("Сессия устарела", show_alert=True)
            return

        job_id = data["job_id"]
        proposal_id = data["proposal_id"]
        new_content = data.get("draft_content") or ""
        edit_steps = list(data.get("edit_steps") or [])
        preview_ids = data.get("review_message_ids")
        preview_heading = data.get("review_heading")

        if not new_content.strip():
            await callback.answer("Пустой отклик", show_alert=True)
            return

        async with AsyncSessionLocal() as session:
            job = await session.scalar(
                select(Job).where(Job.id == uuid.UUID(job_id)).with_for_update()
            )
            proposal = await session.scalar(
                select(Proposal).where(Proposal.id == uuid.UUID(proposal_id)).with_for_update()
            )
            pending = await session.scalar(
                select(TelegramPending)
                .where(TelegramPending.id == uuid.UUID(pending_id))
                .with_for_update()
            )
            if not pending or pending.status != "pending":
                await callback.answer("Already processed", show_alert=True)
                return
            if (
                not job
                or not proposal
                or pending.job_id != job.id
                or pending.proposal_id != proposal.id
                or proposal.job_id != job.id
                or proposal.version != data.get("original_version")
                or proposal.content != data.get("original_content")
                or pending.chat_id != callback.message.chat.id
            ):
                await callback.answer("Карточка устарела", show_alert=True)
                return
            if await delivery_blocks_mutation(session, job_id=job.id):
                await callback.answer("Отправка выполняется или требует сверки", show_alert=True)
                return
            if not await proposal_card_is_current(session, pending.id, job, proposal):
                await callback.answer("Карточка устарела — запросите новую", show_alert=True)
                return
            if proposal:
                proposal.content = new_content
                proposal.version += 1
                proposal.status = "edited"
            await record_proposal_approval(
                session,
                pending.id,
                job,
                proposal,
                actor_user_id=callback.from_user.id,
                chat_id=callback.message.chat.id,
                message_id=callback.message.message_id,
                approval_kind="edited_preview",
            )
            pending.status = "edited"
            await session.commit()
            platform = job.platform if job else "unknown"
            job_context = f"{job.title} {job.description[:400]}" if job else ""

        await state.clear()
        await callback.message.edit_reply_markup(reply_markup=None)

        if await JobPipelineService().is_job_sent(uuid.UUID(job_id)):
            async with AsyncSessionLocal() as session:
                proposal = await session.get(Proposal, uuid.UUID(proposal_id))
                job_for_msg = await session.get(Job, uuid.UUID(job_id))
                pending = await session.get(TelegramPending, uuid.UUID(pending_id))
                allows_edit = pending and await pending_snapshot_is_edit_existing(session, pending.id)
            if not allows_edit:
                duplicate_msg = "⚠️ JobPilot AI: по этому заказу отклик уже был отправлен ранее."
                order_id = _resolve_order_id(job=job_for_msg)
                if order_id:
                    duplicate_msg += f"\n№ заказа: {order_id}"
                await callback.message.answer(duplicate_msg)
                await callback.answer()
                return

        try:
            await callback.answer(_send_progress_answer(platform))
        except Exception:
            pass

        success, send_error, send_debug = await _resume_pipeline(
            job_id, proposal_id, "edited", new_content
        )
        if success and edit_steps:
            await EditPreferenceService().record_edit_steps(
                proposal_id=uuid.UUID(proposal_id),
                job_id=uuid.UUID(job_id),
                platform=platform,
                job_context=job_context,
                edit_steps=edit_steps,
            )
        async with AsyncSessionLocal() as session:
            job = await session.get(Job, uuid.UUID(job_id))
        await callback.message.answer(
            format_send_outcome_message(
                job,
                success=success,
                send_error=send_error,
                send_debug=send_debug,
                edited=True,
            ),
            parse_mode="HTML" if not success else None,
            disable_web_page_preview=not success,
        )
        from app.telegram.review_sent_mark import pack_from_parts

        preview_messages = pack_from_parts(
            new_content,
            pending_id,
            preview_heading if isinstance(preview_heading, str) else None,
            preview_ids if isinstance(preview_ids, list) else None,
        )
        if success:
            await _mark_successful_review(
                callback,
                pending_id,
                send_debug,
                messages=preview_messages,
                edited=True,
            )
        else:
            await _mark_successful_review(
                callback,
                pending_id,
                send_debug,
                messages=preview_messages,
                edited=True,
                line=_review_failure_mark_line(job, send_error, send_debug),
            )

    async def _process_approval(
        callback: CallbackQuery,
        pending_id: str,
        action: str,
    ) -> None:
        async with AsyncSessionLocal() as session:
            pending = await session.get(TelegramPending, uuid.UUID(pending_id))
            if not pending or pending.status != "pending":
                await callback.answer("Already processed", show_alert=True)
                return
            if not pending_matches_callback(pending, callback):
                await callback.answer("Карточка устарела", show_alert=True)
                return
            job_id = str(pending.job_id)
            proposal_id = str(pending.proposal_id)
            job = await session.scalar(
                select(Job).where(Job.id == pending.job_id).with_for_update()
            )
            proposal = await session.scalar(
                select(Proposal).where(Proposal.id == pending.proposal_id).with_for_update()
            )
            await session.refresh(pending, with_for_update=True)
            if not pending_matches_callback(pending, callback):
                await callback.answer("Карточка устарела", show_alert=True)
                return
            if pending.status != "pending":
                await callback.answer("Already processed", show_alert=True)
                return
            if not await proposal_card_is_current(session, pending.id, job, proposal):
                await callback.answer("Карточка устарела — запросите новую", show_alert=True)
                return

            if (
                action in ("approved", "edited")
                and job
                and job.platform == "kwork"
                and blocks_kwork_operator_send()
            ):
                try:
                    await callback.answer("Kwork на паузе", show_alert=True)
                except Exception:
                    pass
                await callback.message.answer(format_kwork_paused_message(job))
                return

            if (
                action in ("approved", "edited")
                and await JobPipelineService().is_job_sent(pending.job_id)
                and not await pending_snapshot_is_edit_existing(session, pending.id)
            ):
                pending.status = "duplicate"
                await session.commit()
                await callback.message.edit_reply_markup(reply_markup=None)
                try:
                    await callback.answer("Уже отправлено", show_alert=True)
                except Exception:
                    pass
                duplicate_msg = (
                    "⚠️ JobPilot AI: по этому заказу отклик уже был отправлен ранее."
                )
                order_id = _resolve_order_id(job=job)
                if order_id:
                    duplicate_msg += f"\n№ заказа: {order_id}"
                await callback.message.answer(duplicate_msg)
                return

            if action == "approved":
                await record_proposal_approval(
                    session,
                    pending.id,
                    job,
                    proposal,
                    actor_user_id=callback.from_user.id,
                    chat_id=callback.message.chat.id,
                    message_id=callback.message.message_id,
                )
            pending.status = action
            proposal = await session.get(Proposal, uuid.UUID(proposal_id))
            if proposal:
                proposal.status = action
            await session.commit()

        await callback.message.edit_reply_markup(reply_markup=None)

        if action == "skipped":
            try:
                await callback.answer("⏭ Skipped")
            except Exception:
                pass
            from app.services.outcome_service import record_outcome_and_learn

            async with AsyncSessionLocal() as session:
                await record_outcome_and_learn(
                    session,
                    job_id=uuid.UUID(job_id),
                    proposal_id=uuid.UUID(proposal_id),
                    status="ignored",
                )
            await callback.message.answer("JobPilot AI: job skipped.")
            await _mark_successful_review(
                callback,
                pending_id,
                None,
                skipped=True,
            )
            return

        try:
            await callback.answer(_send_progress_answer(job.platform if job else None))
        except Exception:
            pass

        success, send_error, send_debug = await _resume_pipeline(job_id, proposal_id, action)
        async with AsyncSessionLocal() as session:
            job = await session.get(Job, uuid.UUID(job_id))
        await callback.message.answer(
            format_send_outcome_message(
                job,
                success=success,
                send_error=send_error,
                send_debug=send_debug,
            ),
            parse_mode="HTML" if not success else None,
            disable_web_page_preview=not success,
        )
        if success:
            await _mark_successful_review(callback, pending_id, send_debug)
        elif action in ("approved", "edited"):
            await _mark_successful_review(
                callback,
                pending_id,
                send_debug,
                line=_review_failure_mark_line(job, send_error, send_debug),
            )
            async with AsyncSessionLocal() as session:
                pending_row = await session.get(TelegramPending, uuid.UUID(pending_id))
            if _send_outcome_is_order_closed(send_error, send_debug):
                try:
                    await callback.message.edit_reply_markup(reply_markup=None)
                except Exception:
                    pass
            elif pending_row and _pending_allows_send_retry(pending_row):
                try:
                    await callback.message.edit_reply_markup(
                        reply_markup=send_retry_keyboard(pending_id)
                    )
                except Exception:
                    logger.warning("Failed to restore send retry keyboard", pending_id=pending_id)

    async def _resume_pipeline(
        job_id: str,
        proposal_id: str,
        approval_status: str,
        edited_content: str | None = None,
    ) -> tuple[bool, str | None, dict[str, Any] | None]:
        pipeline = JobPipelineService()
        base_state = await pipeline.job_to_state(uuid.UUID(job_id))

        async with AsyncSessionLocal() as session:
            proposal = await session.get(Proposal, uuid.UUID(proposal_id))
            content = edited_content or (proposal.content if proposal else "")

        state = {
            **base_state,
            "proposal_id": proposal_id,
            "proposal_content": content,
            "approval_status": approval_status,
            "edited_proposal": edited_content or "",
        }

        graph = compile_jobpilot_graph()
        send_success = False
        send_error: str | None = None
        send_debug: dict[str, Any] | None = None
        if approval_status in ("approved", "edited"):
            sender = ProposalSender()
            if approval_status != "edited" and await sender.is_already_sent(job_id, proposal_id):
                return True, None, None

            from app.agents.graph import send_node

            send_result = await send_node(state)
            state.update(send_result)
            send_success = send_result.get("outcome_status") == "sent"
            send_error = send_result.get("send_error") or None
            send_debug = send_result.get("send_debug") or None
        else:
            result = await graph.ainvoke(state)
            state.update(result)
            send_success = state.get("outcome_status") == "sent"
            send_error = state.get("send_error") or None
            send_debug = state.get("send_debug") or None

        from app.services.outcome_service import record_outcome_and_learn

        outcome_status = state.get("outcome_status", "sent" if send_success else "send_failed")
        async with AsyncSessionLocal() as session:
            await record_outcome_and_learn(
                session,
                job_id=uuid.UUID(job_id),
                proposal_id=uuid.UUID(proposal_id),
                status=outcome_status,
                allow_internal=outcome_status == "send_failed",
            )
        return send_success, send_error, send_debug

    dp["bot_instance"] = bot
    return dp


async def run_bot() -> None:
    settings = get_settings()
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required for JobPilot AI Telegram bot")

    bot = create_telegram_bot(settings.telegram_bot_token, settings)
    redis = Redis.from_url(settings.redis_url)
    cursor_client = None
    dev_agent: DevAgentService | None = None

    if settings.telegram_dev_agent_enabled and settings.cursor_api_key:
        try:
            cursor_client = await create_cursor_client(settings)
            dev_agent = DevAgentService(cursor_client, redis, settings)
            logger.info(
                "Dev agent enabled",
                workspace=resolve_agent_workspace(settings),
                bridge=bool(settings.cursor_bridge_base_url),
            )
        except DevAgentConfigurationError as exc:
            logger.error("Dev agent configuration error", error=str(exc))
        except Exception as exc:
            logger.error("Failed to start Cursor bridge, dev agent disabled", error=str(exc))

    dp = create_dispatcher(dev_agent=dev_agent)

    logger.info("JobPilot AI Telegram bot starting")
    try:
        if settings.telegram_register_commands:
            await register_command_menu(bot, int(settings.telegram_admin_chat_id))
        else:
            logger.info("Skipping Telegram command menu registration (TELEGRAM_REGISTER_COMMANDS=false)")
        await dp.start_polling(bot)
    finally:
        if cursor_client is not None:
            await cursor_client.aclose()


def main() -> None:
    asyncio.run(run_bot())


if __name__ == "__main__":
    main()
