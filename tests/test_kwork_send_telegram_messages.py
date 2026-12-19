from app.services.kwork_browser import KWORK_ORDER_CLOSED_ERROR
from app.telegram.bot import (
    _review_failure_mark_line,
    _send_outcome_is_order_closed,
    format_kwork_order_closed_message,
    format_send_outcome_message,
)


def test_send_outcome_detects_order_closed_by_label() -> None:
    assert _send_outcome_is_order_closed(
        None,
        {"error_label": "order_closed", "reason": "other"},
    )


def test_order_closed_message_is_actionable_without_generic_failure_footer() -> None:
    text = format_kwork_order_closed_message(
        None,
        KWORK_ORDER_CLOSED_ERROR,
        {"job_title": "Fix checkboxes", "job_url": "https://kwork.ru/projects/1"},
    )
    assert "уже закрыт" in text
    assert "SKIP" in text
    assert "Частые причины" not in text
    assert "не ошибка сессии" in text


def test_kwork_failure_keeps_the_reason_without_generic_checklist() -> None:
    body = format_send_outcome_message(
        None,
        success=False,
        send_error="Срок формы не совпадает с одобренным",
        send_debug={
            "platform": "kwork",
            "job_title": "Отражение данных",
            "job_url": "https://kwork.ru/projects/3279770",
            "steps": ["запуск браузера", "вход в Kwork успешен"],
        },
    )
    assert "Срок формы не совпадает с одобренным" in body
    assert "Шаги до ошибки" not in body
    assert "Частые причины" not in body
    assert "kwork.ru/seller" not in body


def test_format_send_outcome_routes_order_closed() -> None:
    body = format_send_outcome_message(
        None,
        success=False,
        send_error=KWORK_ORDER_CLOSED_ERROR,
        send_debug={"error_label": "order_closed"},
    )
    assert "уже закрыт" in body
    assert body.startswith("🚫")


def test_closed_order_review_mark_is_visible_on_the_card() -> None:
    line = _review_failure_mark_line(
        None,
        KWORK_ORDER_CLOSED_ERROR,
        {"error_label": "order_closed", "platform": "kwork"},
    )
    assert line == "🚫 Заказ закрыт на Kwork — отклик не отправлен"
    failed = _review_failure_mark_line(
        None,
        "Срок формы не совпадает с одобренным",
        {"platform": "kwork"},
    )
    assert failed == "❌ Не отправлен на Kwork"


def test_closed_and_failed_review_marks_name_every_platform() -> None:
    from app.services.fl_ru_browser import FL_RU_ORDER_CLOSED_ERROR
    from app.services.weblancer_send import WEBLANCER_ORDER_CLOSED_ERROR

    closed_cases = (
        ("kwork", KWORK_ORDER_CLOSED_ERROR, "Kwork"),
        ("fl_ru", FL_RU_ORDER_CLOSED_ERROR, "FL.ru"),
        ("weblancer", WEBLANCER_ORDER_CLOSED_ERROR, "Weblancer"),
    )
    for platform, error, label in closed_cases:
        closed = _review_failure_mark_line(
            None,
            error,
            {"platform": platform, "error_label": "order_closed"},
        )
        assert closed == f"🚫 Заказ закрыт на {label} — отклик не отправлен"
        failed = _review_failure_mark_line(None, "форма не принята", {"platform": platform})
        assert failed == f"❌ Не отправлен на {label}"
        if platform != "kwork":
            assert "Kwork" not in closed
            assert "Kwork" not in failed
    upwork_failed = _review_failure_mark_line(
        None,
        "proposal form rejected",
        {"platform": "upwork"},
    )
    assert upwork_failed == "❌ Не отправлен на Upwork"
    assert "Kwork" not in upwork_failed
