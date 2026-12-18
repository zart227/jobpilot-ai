"""Poll the Upwork messaging API and create Telegram approval cards for client messages."""

from __future__ import annotations

import hashlib
import html
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select

from app.agents.chat_agent import ChatAgent
from app.config import Settings, get_settings
from app.db.models import InboundMessage, Interaction, Job, Proposal, TelegramInboxPending
from app.db.session import AsyncSessionLocal
from app.services.conversation_context_service import (
    build_chat_agent_state,
    finalize_chat_agent_state,
    load_reply_proposal,
)
from app.services.inbox_approval import capture_inbox_presentation
from app.services.notification_outbox import deliver_notification_outbox, enqueue_notification
from app.services.send_attempt_service import (
    finalize_send_attempt,
    prepare_inbox_reply_send,
)
from app.utils.formatting import extract_site_order_id, sanitize_proposal_text

logger = structlog.get_logger(__name__)

MAX_SEEN_KEYS = 1000
SYSTEM_ACTIONS = frozenset({"", "eo:post"})


@dataclass
class UpworkInboxState:
    seen_keys: list[str]
    last_check_at: float = 0.0

    @classmethod
    def load(cls, path: Path) -> UpworkInboxState:
        if not path.is_file():
            return cls(seen_keys=[])
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                seen_keys=[str(k) for k in data.get("seen_keys", [])][-MAX_SEEN_KEYS:],
                last_check_at=float(data.get("last_check_at", 0)),
            )
        except (json.JSONDecodeError, TypeError, ValueError):
            return cls(seen_keys=[])

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "seen_keys": self.seen_keys[-MAX_SEEN_KEYS:],
                    "last_check_at": self.last_check_at,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def mark_seen(self, key: str) -> None:
        if key in self.seen_keys:
            return
        self.seen_keys.append(key)
        if len(self.seen_keys) > MAX_SEEN_KEYS:
            self.seen_keys = self.seen_keys[-MAX_SEEN_KEYS:]

    def is_seen(self, key: str) -> bool:
        return key in self.seen_keys


@dataclass
class UpworkInboxMessage:
    room_id: str
    room_title: str
    story_id: str
    text: str
    timestamp: int
    message_key: str
    thread: list[dict[str, Any]] = field(default_factory=list)
    raw_room: dict[str, Any] = field(default_factory=dict)
    raw_story: dict[str, Any] = field(default_factory=dict)


def _to_epoch_seconds(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 10_000_000_000:
            number /= 1000
        return int(number)
    text = str(value).strip()
    if not text:
        return 0
    try:
        number = float(text)
        return _to_epoch_seconds(number)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp())
    except ValueError:
        return 0


def _room_id(room: dict[str, Any]) -> str:
    for key in ("roomId", "room_id", "id"):
        value = room.get(key)
        if value:
            return str(value)
    return ""


def _room_title(room: dict[str, Any], fallback: str = "") -> str:
    for key in ("roomName", "roomTitle", "title", "name"):
        value = room.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    users = room.get("users") or room.get("roomUsers") or room.get("participants") or []
    names: list[str] = []
    for user in users if isinstance(users, list) else []:
        if not isinstance(user, dict):
            continue
        name = " ".join(
            part
            for part in (
                str(user.get("firstName") or "").strip(),
                str(user.get("lastName") or "").strip(),
            )
            if part
        )
        name = name or str(user.get("name") or user.get("displayName") or "").strip()
        if name:
            names.append(name)
    return ", ".join(names) if names else (fallback or "Upwork chat")


def _normalize_story(story: dict[str, Any]) -> dict[str, Any] | None:
    action = str(story.get("actionType") or story.get("action") or "")
    if action and action not in SYSTEM_ACTIONS:
        return None
    if story.get("isSystemStory") or story.get("deleted") in (True, 1, "true", "True"):
        return None
    text = str(story.get("message") or story.get("text") or story.get("body") or "").strip()
    if not text:
        return None
    story_id = (
        story.get("storyId")
        or story.get("messageId")
        or story.get("id")
        or ""
    )
    sender_id = (
        story.get("userId")
        or story.get("user_id")
        or story.get("senderId")
        or story.get("from_id")
    )
    org_id = story.get("orgId") or story.get("org_id")
    created = (
        story.get("created")
        or story.get("createdAt")
        or story.get("timestamp")
        or story.get("time")
        or 0
    )
    timestamp = _to_epoch_seconds(created)
    if not story_id:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        story_id = f"v2:{timestamp}:{digest}"
    return {
        "MID": str(story_id),
        "id": str(story_id),
        "message_id": str(story_id),
        "message": text,
        "time": timestamp,
        "from_id": str(sender_id) if sender_id is not None else None,
        "org_id": str(org_id) if org_id is not None else None,
        "from_username": "",
        "type": "text",
        "raw": story,
    }


def _is_client_story(message: dict[str, Any], actor: dict[str, str]) -> bool:
    sender_id = str(message.get("from_id") or "")
    actor_id = str(actor.get("userId") or "")
    if not sender_id:
        return False
    if actor_id and sender_id and sender_id == actor_id:
        return False
    return bool(str(message.get("message") or "").strip())


def _message_key(room_id: str, message: dict[str, Any]) -> str:
    return f"{room_id}:{message.get('MID') or message.get('message_id')}"


def _iter_strings(value: Any, *, limit: int = 500) -> list[str]:
    found: list[str] = []

    def walk(item: Any, depth: int) -> None:
        if len(found) >= limit or depth > 5:
            return
        if isinstance(item, str):
            if item:
                found.append(item)
            return
        if isinstance(item, dict):
            for nested in item.values():
                walk(nested, depth + 1)
            return
        if isinstance(item, list):
            for nested in item[:50]:
                walk(nested, depth + 1)

    walk(value, 0)
    return found


async def find_upwork_job_for_room(
    session,
    room: dict[str, Any],
    stories: list[dict[str, Any]],
) -> tuple[Job | None, Proposal | None]:
    strings = _iter_strings(room) + _iter_strings(stories)
    job_refs: list[str] = []
    for text in strings:
        job_refs.extend(re.findall(r"~0\d{10,}", text))
    seen_refs = {ref for ref in job_refs}
    for ref in seen_refs:
        job = await session.scalar(
            select(Job)
            .where(Job.platform == "upwork", Job.url.ilike(f"%{ref}%"))
            .limit(1)
        )
        if job is not None:
            return job, await load_reply_proposal(session, job.id)

    title = _room_title(room)
    if title and title != "Upwork chat":
        jobs = (
            await session.scalars(
                select(Job)
                .where(Job.platform == "upwork", Job.title.ilike(title))
                .limit(5)
            )
        ).all()
        if len(jobs) == 1:
            job = jobs[0]
            return job, await load_reply_proposal(session, job.id)
    return None, None


async def _generate_reply(
    job: Job,
    proposal: Proposal | None,
    message: UpworkInboxMessage,
    *,
    thread: list[dict[str, Any]],
    actor: dict[str, str],
) -> tuple[str, str]:
    try:
        my_user_id = int(actor["userId"]) if str(actor.get("userId") or "").isdigit() else None
    except (TypeError, ValueError):
        my_user_id = None
    try:
        async with AsyncSessionLocal() as session:
            agent_state = await build_chat_agent_state(
                session,
                job.id,
                client_message=message.text,
                channel="upwork",
                thread_messages=thread or None,
                my_username="",
                my_user_id=my_user_id,
                client_message_id=message.story_id,
                proposal=proposal,
            )
        agent_state = await finalize_chat_agent_state(agent_state)
        result = await ChatAgent().run(agent_state)
        if result.get("pipeline_processing_error"):
            return "", ""
        return str(result.get("chat_intent", "")), str(result.get("chat_reply", ""))
    except Exception as exc:
        logger.warning("Upwork inbox reply generation failed", error=str(exc))
        return "", ""


def format_upwork_client_message_alert(
    message: UpworkInboxMessage,
    *,
    job: Job | None = None,
    chat_intent: str = "",
    chat_reply: str = "",
) -> str:
    room = html.escape(message.room_title)
    text = html.escape(sanitize_proposal_text(message.text))
    if len(text) > 1500:
        text = text[:1497] + "..."
    lines = [
        "💬 <b>Upwork: сообщение от клиента</b>",
        f"<b>Чат:</b> {room}",
    ]
    if job:
        order_id = extract_site_order_id(
            external_id=job.external_id,
            url=job.url,
            platform=job.platform,
        )
        title = html.escape(job.title[:120])
        if order_id:
            lines.append(f"<b>Заказ:</b> {title} (№{html.escape(order_id)})")
        else:
            lines.append(f"<b>Заказ:</b> {title}")
        assessment = (job.raw_data or {}).get("opportunity_assessment") or {}
        task_summary = str(assessment.get("task_summary_ru") or "").strip()
        if task_summary:
            lines.append(f"<b>Суть задачи:</b> {html.escape(task_summary)}")
        if job.url:
            lines.append(f'<a href="{job.url}">Открыть проект</a>')
    else:
        lines.append("<b>Заказ:</b> не определён")
    lines.append("")
    lines.append(f"<b>Сообщение:</b>\n{text}")
    if chat_intent and chat_intent not in ("none", "error"):
        lines.append(f"\n<b>Интент:</b> {html.escape(chat_intent)}")
    if chat_reply.strip():
        reply = html.escape(sanitize_proposal_text(chat_reply))
        if len(reply) > 1200:
            reply = reply[:1197] + "..."
        lines.append(f"\n<b>Черновик ответа:</b>\n{reply}")
    else:
        lines.append(
            "\n<i>Черновик не сгенерирован — нажмите EDIT и напишите ответ.</i>"
        )
    return "\n".join(lines)[:4096]


async def _persist_message(
    settings: Settings,
    message: UpworkInboxMessage,
    *,
    target_chat: int,
    actor: dict[str, str],
) -> str | None:
    async with AsyncSessionLocal() as session:
        existing = await session.scalar(
            select(InboundMessage.id).where(
                InboundMessage.platform == "upwork",
                InboundMessage.message_key == message.message_key,
            )
        )
        if existing is not None:
            return None
        job, proposal = await find_upwork_job_for_room(
            session, message.raw_room, [message.raw_story]
        )
        chat_intent, chat_reply = "", ""
        if job is not None:
            chat_intent, chat_reply = await _generate_reply(
                job,
                proposal,
                message,
                thread=message.thread,
                actor=actor,
            )

        inbound = InboundMessage(
            platform="upwork",
            message_key=message.message_key,
            thread_key=message.room_id,
            kwork_user_id=0,
            kwork_username=message.room_title[:255],
            body=message.text,
            raw_metadata={
                "room_id": message.room_id,
                "room_title": message.room_title,
                "story_id": message.story_id,
                "timestamp": message.timestamp,
                "raw_room": message.raw_room,
                "raw_story": message.raw_story,
            },
            status="received",
        )
        session.add(inbound)
        await session.flush()

        interaction = Interaction(
            job_id=job.id if job else None,
            proposal_id=proposal.id if proposal else None,
            direction="inbound",
            channel="upwork",
            message=message.text,
            intent=chat_intent or None,
            metadata_={
                "room_id": message.room_id,
                "room_title": message.room_title,
                "story_id": message.story_id,
                "message_key": message.message_key,
                "timestamp": message.timestamp,
            },
        )
        session.add(interaction)
        await session.flush()

        pending = TelegramInboxPending(
            platform="upwork",
            external_thread_id=message.room_id,
            interaction_id=interaction.id,
            job_id=job.id if job else None,
            proposal_id=proposal.id if proposal else None,
            kwork_user_id=0,
            kwork_username=message.room_title[:255],
            client_message=message.text,
            draft_reply=chat_reply,
            chat_intent=chat_intent or None,
            chat_id=target_chat,
            status="pending",
        )
        session.add(pending)
        await session.flush()
        await capture_inbox_presentation(session, pending)
        inbound.interaction_id = interaction.id
        inbound.inbox_pending_id = pending.id
        inbound.status = "processed"
        inbound.processed_at = datetime.now(UTC)

        alert_text = format_upwork_client_message_alert(
            message,
            job=job,
            chat_intent=chat_intent,
            chat_reply=chat_reply,
        )
        pending_id = str(pending.id)
        await enqueue_notification(
            kind="inbox_alert",
            idempotency_key=f"inbox_alert:{pending_id}",
            chat_id=target_chat,
            payload={
                "pending_id": pending_id,
                "alert_text": alert_text,
                "review_format": "full_text_v1",
                "review_content": pending.draft_reply,
                "review_heading": (
                    f"Ответ клиенту {pending.kwork_username[:150]} (Upwork).\n"
                    f"Заказ: {pending.job_id or 'не определён'}\n"
                    f"{job.title[:300] if job else ''}\n"
                    f"Входящее сообщение:\n{pending.client_message}"
                ),
            },
            reference_type="telegram_inbox_pending",
            reference_id=pending.id,
            session=session,
        )
        await session.commit()
        return pending_id


def _normalize_thread(stories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for story in stories:
        normalized = _normalize_story(story)
        if normalized:
            messages.append(normalized)
    messages.sort(key=lambda item: int(item.get("time") or 0))
    return messages


async def _collect_messages(
    page,
    *,
    state: UpworkInboxState,
    actor: dict[str, str],
) -> list[UpworkInboxMessage]:
    from app.services.upwork_browser import fetch_upwork_rooms, fetch_upwork_stories

    rooms = await fetch_upwork_rooms(page, limit=50, context=actor)
    collected: list[UpworkInboxMessage] = []
    for room in rooms:
        room_id = _room_id(room)
        if not room_id:
            continue
        try:
            stories = await fetch_upwork_stories(
                page, room_id, limit=50, context=actor
            )
        except Exception as exc:
            logger.warning("Upwork stories fetch failed", room_id=room_id, error=str(exc))
            continue
        thread = _normalize_thread(stories)
        title = _room_title(room, room_id)
        for story in thread:
            if not _is_client_story(story, actor):
                continue
            key = _message_key(room_id, story)
            if state.is_seen(key):
                continue
            collected.append(
                UpworkInboxMessage(
                    room_id=room_id,
                    room_title=title,
                    story_id=str(story.get("MID") or story.get("message_id") or ""),
                    text=str(story.get("message") or ""),
                    timestamp=int(story.get("time") or 0),
                    message_key=key,
                    thread=thread,
                    raw_room=room,
                    raw_story=story.get("raw") or story,
                )
            )
    collected.sort(key=lambda item: item.timestamp)
    return collected


async def check_upwork_inbox(
    settings: Settings | None = None,
    *,
    bot=None,
) -> dict[str, Any]:
    from app.services.upwork_browser import (
        UpworkApiError,
        close_browser,
        launch_browser,
        login,
        open_messages_page,
        upwork_browser_proxy_candidates,
        wait_for_api_context,
    )

    settings = settings or get_settings()
    if not settings.upwork_inbox_check_enabled:
        return {"skipped": True, "reason": "disabled"}
    if not settings.telegram_bot_token or not settings.telegram_admin_chat_id:
        return {"skipped": True, "reason": "no_telegram"}
    storage_state = settings.upwork_storage_state.strip()
    if not (settings.upwork_email and settings.upwork_password) and not (
        storage_state and Path(storage_state).is_file()
    ):
        return {"skipped": True, "reason": "no_credentials"}

    state_path = Path(settings.upwork_inbox_state_file)
    state = UpworkInboxState.load(state_path)
    first_run = not state_path.is_file()
    playwright = browser = None
    try:
        proxy = (upwork_browser_proxy_candidates(settings) or [None])[0]
        playwright, browser, page = await launch_browser(proxy=proxy)
        if not await login(page, settings.upwork_email, settings.upwork_password):
            return {"skipped": True, "error": "login_failed"}
        if not await open_messages_page(page):
            return {"skipped": True, "error": "messages_page_unavailable"}
        actor = await wait_for_api_context(page)
        if not actor.get("token") or not actor.get("orgId") or not actor.get("userId"):
            return {"skipped": True, "error": "api_context_missing"}
        messages = await _collect_messages(page, state=state, actor=actor)
        if first_run:
            for message in messages:
                state.mark_seen(message.message_key)
            state.last_check_at = datetime.now(UTC).timestamp()
            state.save(state_path)
            return {
                "checked": True,
                "initialized": True,
                "seeded": len(messages),
                "notified": 0,
            }
        if not messages:
            state.last_check_at = datetime.now(UTC).timestamp()
            state.save(state_path)
            return {"checked": True, "seeded": 0, "persisted": 0, "notified": 0}
        target_chat = int(settings.telegram_admin_chat_id)
        persisted = 0
        for message in messages:
            try:
                pending_id = await _persist_message(
                    settings,
                    message,
                    target_chat=target_chat,
                    actor=actor,
                )
            except Exception as exc:
                logger.error(
                    "Upwork inbound persist failed",
                    room_id=message.room_id,
                    error=str(exc),
                )
                continue
            state.mark_seen(message.message_key)
            if pending_id:
                persisted += 1
                logger.info(
                    "Upwork inbound persisted",
                    room_id=message.room_id,
                    pending_id=pending_id,
                )
        state.last_check_at = datetime.now(UTC).timestamp()
        state.save(state_path)
        delivered = 0
        if persisted:
            delivery = await deliver_notification_outbox(settings, bot=bot)
            delivered = int(delivery.get("delivered", 0))
        return {
            "checked": True,
            "persisted": persisted,
            "notified": delivered,
        }
    except UpworkApiError as exc:
        logger.warning("Upwork inbox API failed", error=str(exc), status=exc.status)
        return {"skipped": True, "error": str(exc)}
    except Exception as exc:
        logger.error("Upwork inbox check failed", error=str(exc))
        return {"skipped": True, "error": str(exc)}
    finally:
        if playwright is not None and browser is not None:
            await close_browser(playwright, browser)


async def fetch_upwork_thread_with_actor(
    room_id: str,
    settings: Settings | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    from app.services.upwork_browser import fetch_upwork_stories_for_room

    try:
        stories, actor = await fetch_upwork_stories_for_room(room_id)
    except Exception as exc:
        logger.warning("Upwork thread fetch failed", room_id=room_id, error=str(exc))
        return [], {}
    return _normalize_thread(stories), actor


async def fetch_upwork_thread(
    room_id: str,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    thread, _ = await fetch_upwork_thread_with_actor(room_id, settings)
    return thread


async def send_upwork_inbox_reply(
    *,
    thread_id: str,
    username: str,
    reply_text: str,
    pending_id: uuid.UUID,
    interaction_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    proposal_id: uuid.UUID | None = None,
    settings: Settings | None = None,
) -> tuple[bool, str | None]:
    from app.services.upwork_browser import (
        close_browser,
        launch_browser,
        login,
        open_messages_page,
        send_upwork_story,
        upwork_browser_proxy_candidates,
        wait_for_api_context,
    )

    settings = settings or get_settings()
    if not thread_id.strip():
        return False, "upwork_thread_missing"
    claim = await prepare_inbox_reply_send(
        pending_id=pending_id,
        reply_text=reply_text,
        expected_user_id=0,
        expected_username=username,
    )
    if claim.action in ("already_sent", "unchanged"):
        return True, None
    if claim.action != "proceed" or not claim.attempt_id or not claim.claim_token:
        return False, claim.reason or "send_blocked"
    approved = claim.approved_payload
    if not approved:
        return False, "durable_approval_required"
    username = approved["username"]
    reply_text = approved["content"]
    success = False
    error: str | None = None
    debug: dict[str, Any] = {}
    send_started = False
    playwright = browser = None
    try:
        if settings.platform_dry_run:
            success = True
            debug = {"platform": "upwork", "thread_id": thread_id, "dry_run": True}
        else:
            proxy = (upwork_browser_proxy_candidates(settings) or [None])[0]
            playwright, browser, page = await launch_browser(proxy=proxy)
            if not await login(page, settings.upwork_email, settings.upwork_password):
                error = "Не удалось войти в Upwork — проверьте сессию"
            elif not await open_messages_page(page):
                error = "Не удалось открыть чат Upwork"
            else:
                actor = await wait_for_api_context(page)
                send_started = True
                success, error, debug = await send_upwork_story(
                    page,
                    thread_id,
                    reply_text,
                    context=actor,
                )
                debug = dict(debug or {})
                debug["thread_id"] = thread_id
                debug["username"] = username
    except Exception as exc:
        error = str(exc)
        logger.error("Upwork inbox reply failed", thread_id=thread_id, error=error)
    finally:
        if playwright is not None and browser is not None:
            await close_browser(playwright, browser)

    finalized = await finalize_send_attempt(
        claim.attempt_id,
        claim.claim_token,
        success=success,
        error=error,
        platform_response={
            "platform": "upwork",
            "thread_id": thread_id,
            "username": username,
            "dry_run": settings.platform_dry_run,
            **debug,
        },
        ambiguous=send_started and not success,
    )
    if not finalized:
        return False, "Устаревший claim отправки"
    if success:
        if not settings.platform_dry_run:
            try:
                async with AsyncSessionLocal() as session:
                    session.add(
                        Interaction(
                            job_id=job_id,
                            proposal_id=proposal_id,
                            direction="outbound",
                            channel="upwork",
                            message=reply_text,
                            metadata_={
                                "thread_id": thread_id,
                                "pending_id": str(pending_id),
                                "interaction_id": str(interaction_id)
                                if interaction_id
                                else None,
                            },
                        )
                    )
                    await session.commit()
            except Exception as exc:
                logger.warning("Upwork outbound interaction save failed", error=str(exc))
        logger.info("Upwork inbox reply sent", thread_id=thread_id)
        return True, None
    return False, error
