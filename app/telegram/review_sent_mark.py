"""Emoji status mark on a Telegram review pack after send, skip, or close.

The approved body and SHA-256 stay in place. Each bubble only gains a final
status line, so a dry-run cannot look like a live delivery and a closed order
stays visible on the original card.
"""

from __future__ import annotations

import re
import uuid

import structlog
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.db.models import Job, NotificationOutbox, Proposal, TelegramInboxPending, TelegramPending
from app.db.session import AsyncSessionLocal
from app.db.workflow_states import PROPOSAL_STATUS_SIMULATED_SENT
from app.telegram.full_review import review_parts
from app.utils.proxy import create_telegram_bot

logger = structlog.get_logger(__name__)

TELEGRAM_TEXT_LIMIT = 4096
PLATFORM_LABELS = {
    "kwork": "Kwork",
    "upwork": "Upwork",
    "fl_ru": "FL.ru",
    "weblancer": "Weblancer",
}


def platform_label(platform: str | None) -> str:
    return PLATFORM_LABELS.get(platform or "", platform or "площадку")


def sent_mark_line(*, simulated: bool, platform_label: str, edited: bool = False) -> str:
    if simulated:
        return f"🧪 Симуляция: на {platform_label} не уходило"
    verb = "Обновлён" if edited else "Отправлен"
    return f"✅ {verb} на {platform_label}"


def closed_mark_line(platform_label: str) -> str:
    return f"🚫 Заказ закрыт на {platform_label} — отклик не отправлен"


def failed_mark_line(platform_label: str) -> str:
    return f"❌ Не отправлен на {platform_label}"


def skipped_mark_line(platform_label: str | None = None) -> str:
    if platform_label:
        return f"⏭ Пропущен на {platform_label}"
    return "⏭ Пропущен"


_STATUS_MARK_RE = re.compile(
    r"^(?:"
    r"✅ (?:Отправлен|Обновлён) на .+"
    r"|🧪 Симуляция: на .+ не уходило"
    r"|🚫 Заказ закрыт на .+ — отклик не отправлен"
    r"|❌ Не отправлен на .+"
    r"|⏭ Пропущен(?: на .+)?"
    r")$"
)


def _without_status_mark(text: str) -> str:
    trimmed_end = text.rstrip("\n")
    body, separator, tail = trimmed_end.rpartition("\n\n")
    if separator and _STATUS_MARK_RE.fullmatch(tail):
        return body
    return trimmed_end


def apply_sent_mark(text: str, line: str) -> str:
    """Append the status line without trimming the approved body."""
    trimmed_end = _without_status_mark(text)
    if trimmed_end.endswith(line):
        return trimmed_end
    return f"{trimmed_end}\n\n{line}"


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def pack_from_parts(
    content: str,
    reference: str,
    heading: str | None,
    message_ids: list[int] | None,
) -> list[tuple[int, str]] | None:
    if not heading or not message_ids:
        return None
    try:
        texts = review_parts(content, reference, heading)
        ids = [int(item) for item in message_ids]
    except (TypeError, ValueError):
        return None
    if len(texts) != len(ids):
        return None
    return list(zip(ids, texts, strict=True))


def pack_from_payload(payload: dict, reference: str) -> list[tuple[int, str]] | None:
    content = payload.get("review_content")
    heading = payload.get("review_heading")
    raw_ids = payload.get("review_message_ids")
    if (
        not isinstance(content, str)
        or not isinstance(heading, str)
        or not isinstance(raw_ids, list)
    ):
        return None
    stored_reference = payload.get("pending_id")
    if isinstance(stored_reference, str) and stored_reference:
        reference = stored_reference
    return pack_from_parts(content, reference, heading, raw_ids)


def confirmation_pack_from_payload(
    payload: dict,
    reference: str,
    last_message_id: int | None,
) -> list[tuple[int, str]] | None:
    """Mark the confirmation bubble when stored review ids are missing.

    Older cards kept only the last Telegram message id. Consecutive ids are
    not assumed, because another notification can land between review bubbles.
    """
    content = payload.get("review_content")
    heading = payload.get("review_heading")
    if (
        not isinstance(content, str)
        or not isinstance(heading, str)
        or last_message_id is None
    ):
        return None
    stored_reference = payload.get("pending_id")
    if isinstance(stored_reference, str) and stored_reference:
        reference = stored_reference
    try:
        texts = review_parts(content, reference, heading)
        message_id = int(last_message_id)
    except (TypeError, ValueError):
        return None
    if message_id < 1 or not texts:
        return None
    return [(message_id, texts[-1])]


async def mark_chat_messages(
    bot,
    chat_id: int,
    messages: list[tuple[int, str]],
    *,
    simulated: bool = False,
    platform_label: str = "",
    edited: bool = False,
    line: str | None = None,
) -> int:
    """Edit each stored bubble. Returns how many messages changed.

    A Telegram failure on one bubble does not stop the others and does not
    change the send result.
    """
    status_line = line or sent_mark_line(
        simulated=simulated, platform_label=platform_label, edited=edited
    )
    changed = 0
    for message_id, text in messages:
        updated = apply_sent_mark(text, status_line)
        if _utf16_len(updated) > TELEGRAM_TEXT_LIMIT:
            logger.warning("review sent mark skipped, message too long", message_id=message_id)
            continue
        try:
            await bot.edit_message_text(
                updated,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=None,
            )
        except TelegramAPIError as exc:
            if "message is not modified" in str(exc).lower():
                continue
            logger.warning(
                "review sent mark edit failed",
                message_id=message_id,
                error=str(exc)[:200],
            )
            continue
        changed += 1
    if changed:
        logger.info(
            "review pack marked",
            chat_id=chat_id,
            messages=changed,
            simulated=simulated,
            platform=platform_label,
            edited=edited,
        )
    return changed


async def resolve_review_mark(
    pending_id: uuid.UUID,
    send_debug: dict | None,
) -> tuple[bool, str, list[tuple[int, str]] | None]:
    async with AsyncSessionLocal() as session:
        pending = await session.get(TelegramPending, pending_id)
        if not pending:
            return False, platform_label(None), None
        job = await session.get(Job, pending.job_id)
        proposal = await session.get(Proposal, pending.proposal_id)
        outbox = await session.scalar(
            select(NotificationOutbox)
            .where(
                NotificationOutbox.reference_id == pending_id,
                NotificationOutbox.kind == "proposal_approval",
            )
            .order_by(NotificationOutbox.created_at.desc())
            .limit(1)
        )
        last_message_id = pending.message_id or (
            outbox.telegram_message_id if outbox else None
        )
        payload = dict(outbox.payload or {}) if outbox else {}
    label = platform_label(job.platform if job else (send_debug or {}).get("platform"))
    if send_debug and "dry_run" in send_debug:
        simulated = bool(send_debug.get("dry_run"))
    else:
        simulated = bool(proposal and proposal.status == PROPOSAL_STATUS_SIMULATED_SENT)
    pack = pack_from_payload(payload, str(pending_id)) if outbox else None
    if pack is None and outbox:
        pack = confirmation_pack_from_payload(payload, str(pending_id), last_message_id)
    return simulated, label, pack


async def resolve_inbox_review_mark(
    pending_id: uuid.UUID,
) -> tuple[str, list[tuple[int, str]] | None]:
    """Load the inbox review pack for Kwork or Upwork client replies."""
    async with AsyncSessionLocal() as session:
        pending = await session.get(TelegramInboxPending, pending_id)
        if not pending:
            return platform_label(None), None
        outbox = await session.scalar(
            select(NotificationOutbox)
            .where(
                NotificationOutbox.reference_id == pending_id,
                NotificationOutbox.kind == "inbox_alert",
            )
            .order_by(NotificationOutbox.created_at.desc())
            .limit(1)
        )
        last_message_id = pending.message_id or (
            outbox.telegram_message_id if outbox else None
        )
        payload = dict(outbox.payload or {}) if outbox else {}
        platform = pending.platform
    label = platform_label(platform)
    pack = pack_from_payload(payload, str(pending_id)) if outbox else None
    if pack is None and outbox:
        pack = confirmation_pack_from_payload(payload, str(pending_id), last_message_id)
    return label, pack


async def mark_proposal_review_in_chat(
    token: str,
    proposal_id: uuid.UUID,
    *,
    settings=None,
    edited: bool = False,
) -> None:
    """Mark the stored review pack after a send that did not go through the bot callback."""
    async with AsyncSessionLocal() as session:
        pending = await session.scalar(
            select(TelegramPending)
            .where(TelegramPending.proposal_id == proposal_id)
            .order_by(TelegramPending.created_at.desc())
            .limit(1)
        )
        if not pending:
            return
        pending_id = pending.id
        chat_id = pending.chat_id
    try:
        simulated, label, pack = await resolve_review_mark(pending_id, None)
    except SQLAlchemyError as exc:
        logger.warning(
            "review sent mark lookup failed",
            proposal_id=str(proposal_id),
            error=str(exc)[:200],
        )
        return
    if not pack:
        return
    bot = create_telegram_bot(token, settings)
    try:
        await mark_chat_messages(
            bot,
            chat_id,
            pack,
            simulated=simulated,
            platform_label=label,
            edited=edited,
        )
    finally:
        await bot.session.close()


async def mark_confirmed_proposal_review(
    proposal_id: uuid.UUID,
    settings=None,
    *,
    edited: bool = False,
) -> None:
    """Best-effort Telegram update after a proposal send is confirmed."""
    from app.config import get_settings

    settings = settings or get_settings()
    token = (settings.telegram_bot_token or "").strip()
    if not token:
        return
    try:
        await mark_proposal_review_in_chat(
            token,
            proposal_id,
            settings=settings,
            edited=edited,
        )
    except (SQLAlchemyError, TelegramAPIError, OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "confirmed review mark failed",
            proposal_id=str(proposal_id),
            error=str(exc)[:200],
        )
