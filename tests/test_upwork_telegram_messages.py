from datetime import UTC, datetime, timedelta

from app.telegram.bot import (
    _platform_display_name,
    _review_failure_mark_line,
    format_send_outcome_message,
    format_upwork_failure_message,
)
from app.utils.delivery_errors import (
    format_ambiguous_delivery_outcome,
    format_proposal_send_block_message,
)


def test_platform_display_name_upwork() -> None:
    assert _platform_display_name("upwork") == "Upwork"


def test_send_outcome_routes_upwork_not_kwork() -> None:
    body = format_send_outcome_message(
        None,
        success=False,
        send_error="Отправка отклика на Upwork не подтверждена",
        send_debug={
            "platform": "upwork",
            "steps": ["нажата кнопка отправки отклика"],
            "send_attempt_status": "unknown_result",
            "job_url": "https://www.upwork.com/jobs/Foo_~022133186647148504211/",
            "screenshot": "data/upwork_debug/x.png",
        },
    )
    assert body.startswith("❌ JobPilot AI: не удалось отправить отклик на Upwork.")
    assert "Kwork" not in body
    assert "Открыть на Upwork" in body
    assert "сверьте отклик на Upwork" in body
    assert "Частые причины" not in body
    assert "scripts/export_upwork_session.py" in body


def test_upwork_failure_message_shows_steps_and_link() -> None:
    text = format_upwork_failure_message(
        None,
        "Отправка отклика на Upwork не подтверждена",
        {"platform": "upwork", "job_url": "https://www.upwork.com/jobs/Foo_~022133/"},
    )
    assert "Открыть на Upwork" in text
    assert "Kwork" not in text
    assert "Отправка отклика на Upwork не подтверждена" in text


def test_upwork_failure_explains_backoff_and_cdp() -> None:
    moment = datetime.now(UTC) + timedelta(seconds=180)
    text = format_upwork_failure_message(
        None,
        "backoff",
        {
            "platform": "upwork",
            "job_url": "https://www.upwork.com/jobs/Foo_~022133/",
            "reason": (
                "BrowserType.connect_over_cdp: connect ECONNREFUSED 192.168.65.254:9222"
            ),
            "next_attempt_at": moment.isoformat(),
        },
    )
    assert "backoff" not in text
    assert "порт отладки 9222" in text
    assert "start_upwork_chrome.ps1" in text
    assert "export_upwork_session.py" not in text


def test_unknown_result_block_message_uses_upwork_label() -> None:
    text = format_proposal_send_block_message(
        "unknown_result",
        last_error="timeout",
        debug={
            "platform": "upwork",
            "steps": ["нажата кнопка отправки отклика"],
        },
    )
    assert "Upwork" in text
    assert "Kwork" not in text
    assert "unknown_result" not in text


def test_ambiguous_outcome_after_upwork_submit_click() -> None:
    text = format_ambiguous_delivery_outcome(
        "timeout",
        {"platform": "upwork", "steps": ["нажата кнопка отправки отклика"]},
    )
    assert "Upwork" in text
    assert "Kwork" not in text


def test_upwork_review_mark_names_upwork() -> None:
    line = _review_failure_mark_line(
        None,
        "Отправка отклика на Upwork не подтверждена",
        {
            "platform": "upwork",
            "job_url": "https://www.upwork.com/jobs/Foo_~022133186647148504211/",
        },
    )
    assert line == "❌ Не отправлен на Upwork"
    assert "Kwork" not in line


def test_send_outcome_routes_upwork_order_closed() -> None:
    body = format_send_outcome_message(
        None,
        success=False,
        send_error="Заказ закрыт на Upwork — отклики больше не принимаются",
        send_debug={
            "platform": "upwork",
            "error_label": "order_closed",
            "job_title": "Problem with the web forms on my website",
            "job_url": "https://www.upwork.com/jobs/Foo_~022133262434298852222/",
        },
    )
    assert body.startswith("🚫")
    assert "Upwork" in body
    assert "уже закрыт" in body
    assert "Kwork" not in body
    assert "Повторить" not in body
    assert "export_upwork_session.py" not in body


def test_upwork_closed_review_mark() -> None:
    line = _review_failure_mark_line(
        None,
        "Заказ закрыт на Upwork — отклики больше не принимаются",
        {"platform": "upwork", "error_label": "order_closed"},
    )
    assert line == "🚫 Заказ закрыт на Upwork — отклик не отправлен"
    assert "Kwork" not in line
