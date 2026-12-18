from app.telegram.bot import (
    format_send_outcome_message,
    format_upwork_failure_message,
    _platform_display_name,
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
