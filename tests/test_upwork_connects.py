from app.services.kwork_pause import format_connects_balance_line
from app.services.upwork_connects import parse_upwork_connects_remaining
from app.telegram.bot import (
    format_platform_success_message,
    format_send_outcome_message,
)

HISTORY_PAGE = """
Connects History - Upwork
Connects history
122 Connects
Buy Connects
Connects type
All connects
Date	Action	Connects
Earned Connects by completing task
Added 12 Connects
Spent 14 Connects
Spent 1 Connect
"""


def test_parse_upwork_connects_uses_balance_not_history_rows() -> None:
    assert parse_upwork_connects_remaining(HISTORY_PAGE) == 122
    assert parse_upwork_connects_remaining("Available Connects: 54") == 54
    assert parse_upwork_connects_remaining("Spent 14 Connects\nAdded 12 Connects") is None
    assert parse_upwork_connects_remaining("") is None


def test_upwork_success_message_shows_remaining_connects() -> None:
    msg = format_platform_success_message(
        "upwork",
        {"connects_remaining": 122, "platform": "upwork"},
    )
    assert "отклик отправлен на Upwork" in msg
    assert "Осталось 122 коннектов" in msg
    assert "Kwork" not in msg
    outcome = format_send_outcome_message(
        None,
        success=True,
        send_debug={"platform": "upwork", "connects_remaining": 108},
    )
    assert "Осталось 108 коннектов" in outcome
    assert format_connects_balance_line(108) == "Осталось 108 коннектов"
