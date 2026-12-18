from types import SimpleNamespace

from app.utils.proposal_review_text import proposal_task_summary, proposal_terms_line
from app.services.approval_snapshot import kwork_duration_days


def test_upwork_review_terms_use_budget_and_estimate():
    job = SimpleNamespace(
        platform="upwork",
        budget_min=65.0,
        budget_max=65.0,
        budget_currency="USD",
        raw_data={
            "opportunity_assessment": {
                "task_summary_ru": "Исправить ошибку веб-формы.",
                "estimated_calendar_days": 1,
            }
        },
    )
    payload = {
        "platform": "upwork",
        "budget_min": 65.0,
        "budget_max": 65.0,
        "currency": "USD",
        "offer_price": None,
        "duration_days": None,
    }
    assert proposal_task_summary(job) == "Исправить ошибку веб-формы."
    assert proposal_terms_line(job, payload) == "Бюджет: 65 $; срок: 1 дн."


def test_kwork_review_terms_use_offer_and_duration():
    job = SimpleNamespace(
        platform="kwork",
        budget_min=1000.0,
        budget_max=3000.0,
        budget_currency="RUB",
        raw_data={"opportunity_assessment": {"task_summary_ru": "Скрипт."}},
    )
    payload = {
        "platform": "kwork",
        "budget_min": 1000.0,
        "budget_max": 3000.0,
        "currency": "RUB",
        "offer_price": 2000,
        "duration_days": 7,
    }
    assert proposal_task_summary(job) == "Скрипт."
    assert proposal_terms_line(job, payload) == "Цена: 2000 RUB; срок: 7 дн."


def test_kwork_duration_follows_estimated_calendar_days():
    assert kwork_duration_days({"estimated_calendar_days": 1}) == 1
    assert kwork_duration_days({"estimated_calendar_days": 3}) == 3
    assert kwork_duration_days({"estimated_calendar_days": 4}) == 5
    assert kwork_duration_days({"estimated_calendar_days": 6}) == 7
    assert kwork_duration_days({"complexity": "simple"}) == 1
    assert kwork_duration_days({"complexity": "moderate"}) == 3
    assert kwork_duration_days({"complexity": "complex"}) == 7
