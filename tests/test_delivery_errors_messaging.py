from datetime import UTC, datetime, timedelta

from app.utils.delivery_errors import (
    format_ambiguous_delivery_outcome,
    format_proposal_send_block_message,
)


def test_block_message_unknown_result_not_raw_token() -> None:
    text = format_proposal_send_block_message(
        "unknown_result",
        last_error="Page.goto: chrome-error://chromewebdata/",
        debug={"error_label": "exception"},
    )
    assert "unknown_result" not in text
    assert "Kwork" in text or "браузер" in text.lower()


def test_backoff_message_names_cdp_outage_and_wait() -> None:
    moment = datetime.now(UTC) + timedelta(seconds=180)
    text = format_proposal_send_block_message(
        "backoff",
        last_error=(
            "Ошибка отправки отклика на Upwork: BrowserType.connect_over_cdp: "
            "connect ECONNREFUSED 192.168.65.254:9222\nCall log:\n  - ws"
        ),
        debug={"platform": "upwork", "next_attempt_at": moment.isoformat()},
        platform="upwork",
    )
    assert "backoff" not in text
    assert "через 3 мин" in text
    assert "порт отладки 9222" in text
    assert "Call log" not in text


def test_block_message_already_sending() -> None:
    text = format_proposal_send_block_message("already_sending")
    assert "уже выполняется" in text.lower()


def test_ambiguous_outcome_after_submit_click() -> None:
    text = format_ambiguous_delivery_outcome(
        "timeout",
        {"steps": ["нажатие «Предложить»", "ожидание"]},
    )
    assert "Мои отклики" in text
