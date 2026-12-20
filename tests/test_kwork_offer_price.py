import pytest

from app.utils.formatting import (
    kwork_form_price_bounds,
    parse_kwork_price_placeholder,
    resolve_kwork_offer_price,
    sync_kwork_proposal_price,
    validate_kwork_offer_price_for_budget,
)


def test_resolve_kwork_offer_price_respects_ai_minimum() -> None:
    assessment = {"minimum_price_rub": 1500}
    price = resolve_kwork_offer_price(1000, 3000, assessment, 20.0)
    assert price == 1500


def test_resolve_kwork_offer_price_ignores_trivial_ai_minimum_on_large_budget() -> None:
    assessment = {"minimum_price_rub": 500}
    price = resolve_kwork_offer_price(20000, 60000, assessment, 15.0)
    assert price == 17000


def test_resolve_kwork_offer_price_prefers_lower_credible_assessment() -> None:
    assessment = {"minimum_price_rub": 12000}
    price = resolve_kwork_offer_price(20000, 60000, assessment, 15.0)
    assert price == 12000


def test_kwork_form_price_bounds_follow_live_placeholder_rule() -> None:
    assert kwork_form_price_bounds(20000, 60000) == (4000, 60000)
    assert kwork_form_price_bounds(1500, 4500) == (500, 4500)
    assert kwork_form_price_bounds(3000, 9000) == (600, 9000)
    assert kwork_form_price_bounds(5000, 15000) == (1000, 15000)
    assert kwork_form_price_bounds(100000, 200000) == (20000, 200000)


def test_parse_kwork_price_placeholder_reads_specified_min_and_max() -> None:
    assert parse_kwork_price_placeholder("4 000 - 60 000") == (4000, 60000)
    assert parse_kwork_price_placeholder("20 000 - 200 000") == (20000, 200000)
    assert parse_kwork_price_placeholder("500 - 3 000") == (500, 3000)


def test_resolve_kwork_offer_price_raises_to_specified_form_min() -> None:
    assessment = {"minimum_price_rub": 1500}
    price = resolve_kwork_offer_price(20000, 60000, assessment, 25.0)
    assert price == 4000


def test_resolve_kwork_offer_price_keeps_ai_min_above_form_min() -> None:
    assessment = {"minimum_price_rub": 3000}
    price = resolve_kwork_offer_price(5000, 15000, assessment, 25.0)
    assert price == 3000


def test_validate_kwork_offer_price_rejects_below_kwork_floor() -> None:
    with pytest.raises(ValueError, match="минимума Kwork"):
        validate_kwork_offer_price_for_budget(500, 20000, 60000, discount_percent=15.0)
    with pytest.raises(ValueError, match="минимума Kwork"):
        validate_kwork_offer_price_for_budget(1500, 20000, 60000, discount_percent=25.0)


def test_validate_kwork_offer_price_allows_competitive_bid() -> None:
    validate_kwork_offer_price_for_budget(15000, 20000, 60000, discount_percent=25.0)
    validate_kwork_offer_price_for_budget(12000, 20000, 60000, discount_percent=25.0)
    validate_kwork_offer_price_for_budget(3000, 5000, 15000, discount_percent=25.0)
    validate_kwork_offer_price_for_budget(4000, 20000, 60000, discount_percent=25.0)


def test_sync_kwork_proposal_price_replaces_inline_phrase() -> None:
    text = (
        "Добрый день! Сделаю интеграцию. "
        "Моя цена за выполнение всех задач составляет 500 ₽.\n\n1. Вопрос?"
    )
    synced = sync_kwork_proposal_price(text, 17000)
    assert "500" not in synced
    assert "17 000 ₽" in synced


def test_sync_kwork_proposal_price_replaces_wrong_amount() -> None:
    text = (
        "Добрый день!\n\n"
        "Сделаю парсер на Python.\n"
        "Моя цена за выполнение составит 1 500 ₽.\n\n"
        "1. Какой формат выгрузки?"
    )
    synced = sync_kwork_proposal_price(text, 1200)
    assert "1 500" not in synced
    assert "1 200 ₽" in synced
    assert synced.count("Моя цена за выполнение") == 1


def test_price_replacement_preserves_preceding_lines():
    text = "Привет\nСделаю задачу\nСтоимость 1500 ₽."
    result = sync_kwork_proposal_price(text, 500)
    assert "Привет\nСделаю задачу" in result
    assert "500 ₽" in result


def test_conflicting_inline_price_is_not_silently_erased():
    with pytest.raises(ValueError):
        sync_kwork_proposal_price("Моя цена за выполнение составит 500 ₽.\nЗа работу возьму 3 000 ₽.", 500)


def test_review_rejects_price_conflicting_with_assessment():
    import uuid

    from app.db.models import Job, Proposal
    from app.services.approval_snapshot import proposal_card_payload
    from app.utils.formatting import kwork_text_price_matches

    job_id = uuid.uuid4()
    job = Job(id=job_id, platform="kwork", external_id="test", title="t", description="d",
              budget_min=1000, budget_max=3000, budget_currency="RUB",
              raw_data={"opportunity_assessment": {"minimum_price_rub": 1500}})
    proposal = Proposal(id=uuid.uuid4(), job_id=job_id, version=1,
                        content="Выполню работу за 500 ₽.")
    payload = proposal_card_payload(job, proposal)
    assert payload["content"] == proposal.content and payload["offer_price"] == 1500
    assert not kwork_text_price_matches(proposal.content, payload["offer_price"])
