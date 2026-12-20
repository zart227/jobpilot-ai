import re
from urllib.parse import urlparse

import structlog


def extract_site_order_id(
    *,
    external_id: str | None = None,
    url: str | None = None,
    platform: str | None = None,
) -> str | None:
    """Return the marketplace order/project id shown on the source site."""
    if url:
        if platform in ("kwork", "fl_ru") or "kwork.ru" in url or "fl.ru" in url:
            match = re.search(r"/projects/(\d+)", url)
            if match:
                return match.group(1)
        if platform == "weblancer" or "weblancer.net" in url:
            match = re.search(r"-(\d+)/?$", urlparse(url).path)
            if match:
                return match.group(1)

    if external_id:
        if platform == "weblancer" or external_id.startswith("weblancer-"):
            match = re.search(r"(\d+)", external_id)
            if match:
                return match.group(1)
        if platform == "fl_ru" or external_id.startswith("fl_ru-"):
            match = re.search(r"(\d+)", external_id)
            if match:
                return match.group(1)
        if platform == "kwork" or external_id.startswith("kwork-"):
            match = re.search(r"(\d+)", external_id)
            if match:
                return match.group(1)
        return external_id

    return None


def normalize_ru_number(text: str) -> str:
    """Join spaced thousands: '10 000' -> '10000'."""
    cleaned = text.replace("\xa0", " ")
    return re.sub(r"(?<=\d) (?=\d)", "", cleaned)


def competitive_offer_price(
    budget_min: float | None,
    budget_max: float | None,
    discount_percent: float = 15.0,
    min_price: int = 500,
) -> int | None:
    """
    Kwork stores buyer desired budget in budget_min and allowable cap in budget_max.
    Bid below desired to stay competitive (especially without reviews).
    """
    desired = budget_min if budget_min is not None else budget_max
    if not desired:
        return None

    desired_int = int(desired)
    price = int(desired_int * (1 - discount_percent / 100))
    price = (price // 500) * 500
    price = max(min_price, price)

    if price >= desired_int:
        price = max(min_price, ((desired_int - 500) // 500) * 500)

    if budget_max is not None:
        cap = int(budget_max)
        if price > cap:
            price = max(min_price, (cap // 500) * 500)

    return price


def parse_kwork_price_placeholder(placeholder: str | None) -> tuple[int, int] | None:
    """Read the min/max printed in the Kwork cost field, e.g. «4 000 - 60 000»."""
    if not placeholder:
        return None
    text = normalize_ru_number(placeholder.replace("\xa0", " "))
    match = re.search(r"(\d+)\s*[-–—]\s*(\d+)", text)
    if not match:
        return None
    low, high = int(match.group(1)), int(match.group(2))
    if low <= 0 or high < low:
        return None
    return low, high


def kwork_form_price_bounds(
    budget_min: float | None,
    budget_max: float | None,
) -> tuple[int, int | None]:
    """Kwork offer form allows 20% of the desired budget, but not below 500 ₽."""
    form_min = 500
    if budget_min is not None and float(budget_min) > 0:
        form_min = max(500, int(float(budget_min) * 0.2))
    form_max = int(budget_max) if budget_max is not None else None
    return form_min, form_max


def resolve_kwork_offer_price(
    budget_min: float | None,
    budget_max: float | None,
    assessment: dict | None,
    discount_percent: float,
    *,
    min_price: int = 500,
) -> int | None:
    """Single bid used in Telegram review, proposal text and Kwork form."""
    competitive = competitive_offer_price(
        budget_min, budget_max, discount_percent, min_price
    )
    assessed: int | None = None
    if assessment:
        raw = assessment.get("minimum_price_rub")
        if type(raw) is int and raw >= min_price:
            assessed = raw
    if competitive is None and assessed is None:
        return None
    if competitive is None:
        price = assessed
    elif assessed is None or (assessed <= min_price and competitive > min_price):
        price = competitive
    else:
        # As low as credible: min(formula, AI scope estimate), but never below AI minimum.
        price = max(assessed, min(competitive, assessed))
    form_min, form_max = kwork_form_price_bounds(budget_min, budget_max)
    price = max(price, form_min)
    if form_max is not None and price > form_max:
        price = form_max
    return price


def validate_kwork_offer_price_for_budget(
    offer_price: int,
    budget_min: float | None,
    budget_max: float | None,
    *,
    discount_percent: float | None = None,
    form_min: int | None = None,
    form_max: int | None = None,
) -> None:
    inferred_min, inferred_max = kwork_form_price_bounds(budget_min, budget_max)
    low = form_min if form_min is not None else inferred_min
    high = form_max if form_max is not None else inferred_max
    if high is not None and offer_price > high:
        raise ValueError(
            f"Цена отклика {offer_price} ₽ выше бюджета заказа (до {high} ₽)"
        )
    if offer_price < low:
        raise ValueError(
            f"Цена отклика {offer_price} ₽ ниже минимума Kwork для этого заказа (от {low} ₽)"
        )


def format_offer_price(
    budget_min: float | None,
    budget_max: float | None,
    currency: str = "RUB",
    discount_percent: float = 15.0,
) -> str | None:
    price = competitive_offer_price(budget_min, budget_max, discount_percent)
    if price is None:
        return None
    symbol = {"RUB": "₽", "USD": "$", "EUR": "€"}.get(currency, currency)
    return f"{price:,}".replace(",", " ") + f" {symbol}"


def format_budget(
    budget_min: float | None,
    budget_max: float | None,
    currency: str = "USD",
    platform: str | None = None,
) -> str:
    if platform == "kwork" and currency == "RUB":
        if budget_max is not None and budget_max < 50:
            budget_min, budget_max = None, None
        elif budget_min is not None and budget_min < 50 and not budget_max:
            budget_min = None

    symbol = {"RUB": "₽", "USD": "$", "EUR": "€"}.get(currency, currency)

    def fmt(value: float) -> str:
        if value == int(value):
            return f"{int(value):,}".replace(",", " ")
        return f"{value:,.2f}".replace(",", " ")

    if platform == "kwork" and budget_min and budget_max and budget_min != budget_max:
        return (
            f"желаемый до {fmt(budget_min)} {symbol} "
            f"(допустимый до {fmt(budget_max)} {symbol})"
        )
    if budget_min and budget_max and budget_min != budget_max:
        return f"{fmt(budget_min)} – {fmt(budget_max)} {symbol}"
    if budget_max:
        prefix = "до " if platform == "kwork" else ""
        return f"{prefix}{fmt(budget_max)} {symbol}"
    if budget_min:
        return f"от {fmt(budget_min)} {symbol}"
    return "Не указан"


def ensure_greeting(text: str, language: str = "ru") -> str:
    text = text.strip()
    if not text:
        return text
    head = text[:40].lower()
    if language == "ru":
        if not any(g in head for g in ("здравствуйте", "добрый день", "добрый вечер")):
            return f"Здравствуйте. {text}"
    elif not any(g in head for g in ("hello", "hi", "dear")):
        return f"Hello. {text}"
    return text


def detect_job_language(title: str, description: str) -> str:
    sample = f"{title} {description[:200]}"
    return "ru" if re.search(r"[а-яА-ЯёЁ]", sample) else "en"


def sanitize_proposal_text(text: str) -> str:
    """Plain text only: no markdown asterisks or em dashes."""
    text = re.sub(r"\*+([^*]+)\*+", r"\1", text)
    text = text.replace("—", ", ")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


KWORK_MIN_OFFER_CHARS = 150
KWORK_MAX_OFFER_CHARS = 2000
KWORK_OFFER_TITLE_MAX = 80


def normalize_kwork_offer_title(title: str) -> str:
    """Single-line offer title for Kwork new_offer forms (shown in Telegram snapshot)."""
    text = re.sub(r"\s+", " ", (title or "").strip())
    if len(text) < 5:
        text = (text or "Отклик на заказ")[:KWORK_OFFER_TITLE_MAX]
    return text[:KWORK_OFFER_TITLE_MAX]

KWORK_GENERIC_PHRASES = (
    "имею большой опыт",
    "готов взяться",
    "качественно и в срок",
    "с восьмилетним стажем",
    "более 1000",
    "уникальное предложение",
    "лучшие цены",
)

_KWORK_PRICE_LINE_RE = re.compile(
    r"^[ \t]*(?:моя цена за выполнение(?:\s+всех\s+задач)?\s+(?:составит|составляет)"
    r"|стоимость|цена за выполнение)"
    r"[ \t:]*\d[\d \t\u00a0]*[ \t]*(?:₽|руб\.?)[ \t.!?]*$",
    re.IGNORECASE | re.MULTILINE,
)
_KWORK_RUBLE_AMOUNT_RE = re.compile(
    r"(?:(\d[\d \t\u00a0]*)[ \t]*(?:₽|руб\.?)|₽[ \t]*(\d[\d \t\u00a0]*))",
    re.IGNORECASE,
)
_KWORK_INLINE_PRICE_PHRASE_RE = re.compile(
    r"моя цена за выполнение(?:\s+всех\s+задач)?\s+(?:составит|составляет)\s+"
    r"\d[\d \t\u00a0]*\s*(?:₽|руб\.?)\.?",
    re.IGNORECASE,
)


def kwork_text_price_matches(text: str, offer_price: int | None) -> bool:
    if type(offer_price) is not int or offer_price < 500:
        return False
    amounts = (int(re.sub(r"\s", "", match.group(1) or match.group(2))) for match in _KWORK_RUBLE_AMOUNT_RE.finditer(text))
    return all(amount == offer_price for amount in amounts)


def _format_offer_amount(offer_price: int, currency: str = "RUB") -> str:
    symbol = {"RUB": "₽", "USD": "$", "EUR": "€"}.get(currency, currency)
    return f"{offer_price:,}".replace(",", " ") + f" {symbol}"


def _canonical_kwork_price_line(offer_price: int, currency: str = "RUB") -> str:
    return f"Моя цена за выполнение составит {_format_offer_amount(offer_price, currency)}."


def sync_kwork_proposal_price(
    text: str,
    offer_price: int,
    *,
    currency: str = "RUB",
) -> str:
    """Replace LLM-invented amounts with the approved offer price."""
    if not text or offer_price < 500:
        return text
    line = _canonical_kwork_price_line(offer_price, currency)
    base = _KWORK_INLINE_PRICE_PHRASE_RE.sub(line, text)
    base = _KWORK_PRICE_LINE_RE.sub(line, base)
    amounts = [int(re.sub(r"\s", "", match.group(1) or match.group(2))) for match in _KWORK_RUBLE_AMOUNT_RE.finditer(base)]
    if any(amount != offer_price for amount in amounts):
        raise ValueError("Текст содержит цену, не совпадающую с оценкой")
    if amounts:
        return base
    return f"{base.rstrip()}\n\n{line}"


def kwork_greeting(client_name: str | None) -> str:
    name = (client_name or "").strip()
    if name:
        return f"Добрый день, {name}!"
    return "Добрый день!"


def ensure_kwork_greeting(text: str, client_name: str | None = None) -> str:
    stripped = text.strip()
    if not stripped:
        return kwork_greeting(client_name)

    lower = stripped.lower()
    if any(
        lower.startswith(g)
        for g in ("здравствуйте", "добрый день", "добрый вечер", "привет", "добрый")
    ):
        if client_name and client_name.lower() not in lower[:80]:
            stripped = re.sub(
                r"^(Здравствуйте|Добрый день|Добрый вечер|Привет)[!.]?\s*",
                f"{kwork_greeting(client_name)} ",
                stripped,
                count=1,
                flags=re.IGNORECASE,
            )
        return stripped
    return f"{kwork_greeting(client_name)} {stripped}"


def compose_kwork_submission(
    proposal: str,
    execution_plan: str | None = None,
    timeline: str | None = None,
) -> str:
    """Prepare proposal text for Kwork (only PROPOSAL is sent; plan/timeline are internal)."""
    text = sanitize_proposal_text(proposal)
    if len(text) < KWORK_MIN_OFFER_CHARS:
        text = f"{text}\n\nГотов приступить к задаче в ближайшее время."
    if len(text) > KWORK_MAX_OFFER_CHARS:
        structlog.get_logger(__name__).warning(
            "Kwork submission exceeds platform limit",
            length=len(text),
            max_chars=KWORK_MAX_OFFER_CHARS,
        )
    return text


def finalize_kwork_proposal(
    text: str,
    *,
    client_name: str | None,
    offer_price: int | None,
    currency: str = "RUB",
) -> str:
    if not text:
        return text

    text = ensure_kwork_greeting(text, client_name)

    lower = text.lower()
    for phrase in KWORK_GENERIC_PHRASES:
        if phrase in lower:
            structlog.get_logger(__name__).warning(
                "Kwork proposal contains generic phrase",
                phrase=phrase,
            )

    if offer_price:
        text = sync_kwork_proposal_price(text, offer_price, currency=currency)
        formatted = _format_offer_amount(offer_price, currency)
        if formatted not in text and str(offer_price) not in text:
            text = f"{text.rstrip()}\n\nСтоимость: {formatted}."

    if "?" not in text:
        text = (
            f"{text.rstrip()}\n\n"
            "Уточню пару моментов по задаче:\n"
            "1. Есть ли дополнительные требования, не указанные в описании?\n"
            "2. Насколько критичны сроки?"
        )

    return compose_kwork_submission(text)


def ensure_proposal_greeting(text: str, language: str = "ru") -> str:
    """Prepend a greeting if the proposal does not start with one."""
    stripped = text.lstrip()
    if not stripped:
        return text
    lower = stripped.lower()
    lang = "ru" if language.startswith("ru") else "en"
    greetings_ru = ("здравствуйте", "добрый день", "добрый вечер", "привет", "добрый")
    greetings_en = ("hello", "hi", "dear", "good morning", "good afternoon", "hey")
    greetings = greetings_ru if lang == "ru" else greetings_en
    if any(lower.startswith(g) for g in greetings):
        return text
    greeting = "Здравствуйте." if lang == "ru" else "Hello."
    return f"{greeting} {stripped}"
