from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest

from app.telegram.full_review import review_parts, send_full_review
from app.telegram.review_sent_mark import (
    apply_sent_mark,
    closed_mark_line,
    confirmation_pack_from_payload,
    failed_mark_line,
    mark_chat_messages,
    pack_from_parts,
    pack_from_payload,
    sent_mark_line,
    skipped_mark_line,
)


def test_sent_mark_names_every_platform_and_keeps_dry_run_distinct():
    for label in ("Kwork", "FL.ru", "Weblancer", "Upwork"):
        live = sent_mark_line(simulated=False, platform_label=label)
        simulated = sent_mark_line(simulated=True, platform_label=label)
        edited = sent_mark_line(simulated=False, platform_label=label, edited=True)
        assert live == f"✅ Отправлен на {label}"
        assert simulated == f"🧪 Симуляция: на {label} не уходило"
        assert edited == f"✅ Обновлён на {label}"
        assert "Отправлен" not in simulated
        assert closed_mark_line(label) == f"🚫 Заказ закрыт на {label} — отклик не отправлен"
        assert failed_mark_line(label) == f"❌ Не отправлен на {label}"
        assert skipped_mark_line(label) == f"⏭ Пропущен на {label}"
    assert skipped_mark_line() == "⏭ Пропущен"


def test_mark_appends_after_exact_body_and_is_idempotent():
    content = "  Цена 1 500 ₽\n\nВопрос?"
    parts = review_parts(content, "card", "Отклик: API")
    exact = next(part for part in parts if part.startswith("Точный текст"))
    line = sent_mark_line(simulated=False, platform_label="Kwork")
    marked = apply_sent_mark(exact, line)
    assert marked.endswith(f"\n\n{line}")
    assert marked.split("\n\n", 1)[1].removesuffix(f"\n\n{line}") == content
    assert apply_sent_mark(marked, line) == marked
    confirmation = parts[-1]
    assert "SHA-256:" in confirmation
    assert confirmation in apply_sent_mark(confirmation, line)
    closed = apply_sent_mark(marked, closed_mark_line("Kwork"))
    assert closed.endswith("🚫 Заказ закрыт на Kwork — отклик не отправлен")
    assert "✅ Отправлен на Kwork" not in closed
    assert content in closed


@pytest.mark.asyncio
async def test_review_parts_match_what_the_chat_receives():
    content = "Exact body"
    heading = "Отклик: title"
    send = AsyncMock(return_value=SimpleNamespace(message_id=1))
    await send_full_review(
        send, content=content, reference="card", heading=heading, markup=object()
    )
    assert [call.args[0] for call in send.await_args_list] == review_parts(content, "card", heading)


def test_pack_requires_one_id_per_bubble():
    payload = {
        "review_content": "Hello",
        "review_heading": "Отклик",
        "review_message_ids": [10, 11],
    }
    assert pack_from_payload(payload, "card") is None
    ids = [10, 11, 12]
    pack = pack_from_parts("Hello", "card", "Отклик", ids)
    assert pack is not None
    assert [message_id for message_id, _ in pack] == ids
    assert pack[0][1] == "Отклик"
    assert pack[1][1].startswith("Точный текст • card")
    assert pack[2][1].startswith("Подтверждение • card")
    fallback = confirmation_pack_from_payload(
        {"review_content": "Hello", "review_heading": "Отклик", "pending_id": "card"},
        "other",
        33,
    )
    assert fallback == [(33, review_parts("Hello", "card", "Отклик")[-1])]
    assert confirmation_pack_from_payload(
        {"review_content": "Hello", "review_heading": "Отклик"},
        "card",
        None,
    ) is None


@pytest.mark.asyncio
async def test_mark_edits_every_bubble_and_skips_a_telegram_failure():
    bot = SimpleNamespace(edit_message_text=AsyncMock(side_effect=[
        TelegramBadRequest(method=SimpleNamespace(text=""), message="message is not modified"),
        None,
        TelegramBadRequest(method=SimpleNamespace(text=""), message="message to edit not found"),
    ]))
    changed = await mark_chat_messages(
        bot,
        7,
        [(1, "Отклик"), (2, "Точный текст • c • часть 1/1\n\nbody"), (3, "Подтверждение")],
        simulated=False,
        platform_label="FL.ru",
    )
    assert changed == 1
    assert bot.edit_message_text.await_count == 3
    marked = bot.edit_message_text.await_args_list[1].args[0]
    assert marked.endswith("✅ Отправлен на FL.ru")
    assert "body" in marked
    assert bot.edit_message_text.await_args_list[1].kwargs["reply_markup"] is None


@pytest.mark.asyncio
async def test_closed_order_mark_is_visible_on_every_review_bubble():
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    line = closed_mark_line("Kwork")
    changed = await mark_chat_messages(
        bot,
        7,
        [(1, "Отклик"), (2, "Точный текст • c • часть 1/1\n\nbody"), (3, "Подтверждение")],
        line=line,
    )
    assert changed == 3
    for call in bot.edit_message_text.await_args_list:
        assert call.args[0].endswith(line)
        assert "body" in call.args[0] or call.args[0].startswith(("Отклик", "Подтверждение"))


@pytest.mark.asyncio
async def test_outbox_stores_every_review_message_id(monkeypatch):
    from app.services import notification_outbox

    ids = iter(range(10, 13))

    async def send_message(*_args, **_kwargs):
        return SimpleNamespace(message_id=next(ids))

    recorded: dict = {}

    async def capture(outbox_id, message_id, token, review_message_ids=None):
        recorded["ids"] = list(review_message_ids or [])
        recorded["final"] = message_id
        return True

    monkeypatch.setattr(notification_outbox, "_mark_delivery_success", capture)
    monkeypatch.setattr(notification_outbox, "_claim_is_active", AsyncMock(return_value=True))
    row = SimpleNamespace(
        id="e",
        claim_token="synthetic-token",
        payload={
            "alert_text": "card",
            "pending_id": "p",
            "platform": "weblancer",
            "review_format": "full_text_v1",
            "review_content": "Hello",
            "review_heading": "Отклик: title",
        },
        reference_id="p",
        kind="proposal_approval",
        chat_id=1,
    )
    delivered = await notification_outbox._send_outbox_row(
        SimpleNamespace(send_message=send_message), row
    )
    assert delivered
    assert recorded["ids"] == [10, 11, 12]
    assert recorded["final"] == 12
