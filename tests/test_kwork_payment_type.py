from app.services.kwork_browser import kwork_payment_option_matches

FULL_ORDER = (
    "Целиком, когда заказ выполнен "
    "Оплата поступит после успешного завершения всего заказа."
)
STAGED_ORDER = (
    "По мере выполнения задач "
    "Оплата поступит частями по мере выполнения согласованных задач."
)


def test_legacy_safe_deal_matches_old_kwork_label() -> None:
    assert kwork_payment_option_matches("Безопасная", "Безопасная сделка") is True
    assert kwork_payment_option_matches("Безопасная сделка", "Безопасная сделка") is True


def test_legacy_safe_deal_matches_new_full_payment_order() -> None:
    assert kwork_payment_option_matches("Безопасная", FULL_ORDER) is True
    assert kwork_payment_option_matches("Безопасная сделка", FULL_ORDER) is True


def test_legacy_safe_deal_does_not_match_staged_payment_order() -> None:
    assert kwork_payment_option_matches("Безопасная", STAGED_ORDER) is False


def test_explicit_payment_order_labels_match_their_options() -> None:
    assert kwork_payment_option_matches("Целиком, когда заказ выполнен", FULL_ORDER) is True
    assert kwork_payment_option_matches("По мере выполнения задач", STAGED_ORDER) is True
    assert kwork_payment_option_matches("По мере выполнения задач", FULL_ORDER) is False


def test_unrelated_payment_label_does_not_match() -> None:
    assert kwork_payment_option_matches("Наличными", FULL_ORDER) is False
