from __future__ import annotations

from types import SimpleNamespace

from app.scrapers.upwork import parse_upwork_connects_required
from app.telegram.bot import format_job_alert


def test_parse_upwork_connects_required_reads_proposal_cost() -> None:
    text = (
        "Backend Engineer, Kafka and Python (Hiring Today) "
        "Send a proposal for: 26 Connects Available Connects: 112"
    )
    assert parse_upwork_connects_required(text) == 26
    assert parse_upwork_connects_required("Send a proposal for: 1 Connect") == 1
    assert parse_upwork_connects_required("Available Connects: 112") is None
    assert parse_upwork_connects_required("Spent 14 Connects") is None
    assert parse_upwork_connects_required("") is None


def test_upwork_alert_shows_connects_cost() -> None:
    job = SimpleNamespace(
        platform="upwork",
        title="Fix checkout validation",
        budget_min=50,
        budget_max=50,
        budget_currency="USD",
        client_id=None,
        client=None,
        score_breakdown={},
        raw_data={"connects_required": 16},
        url="https://www.upwork.com/jobs/~01",
        description="Fix one bug",
        external_id="abc",
    )
    proposal = SimpleNamespace(content="I can fix the checkout validation.")
    text = format_job_alert(job, proposal, 80)
    assert "<b>Коннекты:</b> 16" in text


def test_kwork_alert_shows_one_connect_per_offer() -> None:
    job = SimpleNamespace(
        platform="kwork",
        title="Небольшой скрипт",
        budget_min=1000,
        budget_max=1500,
        budget_currency="RUB",
        client_id=None,
        client=None,
        score_breakdown={},
        raw_data={"opportunity_assessment": {"minimum_price_rub": 1000}},
        url="https://kwork.ru/projects/1",
        description="Скрипт",
        external_id="kwork-1",
    )
    proposal = SimpleNamespace(content="Сделаю скрипт за 1000 ₽.")
    text = format_job_alert(job, proposal, 70)
    assert "<b>Коннекты:</b> 1" in text
