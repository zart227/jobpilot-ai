"""Run actual adapter JavaScript against synthetic offline HTML, never Kwork.

Opt in with JOBPILOT_BROWSER_TESTS=1. Missing/blocked Chromium is a failure when
opted in; default unit runs explicitly skip these browser-dependent checks.
"""

import os
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from app.services.kwork_browser import (
    _click_submit_offer_button,
    _collect_visible_form_errors,
    _fill_offer_form,
    _fill_offer_title,
    _select_duration,
    _verify_approved_form,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("JOBPILOT_BROWSER_TESTS") != "1",
    reason="explicit offline Chromium opt-in required",
)
FIXTURE = Path(__file__).parent / "fixtures/kwork/offer_form_synthetic.html"
CONTENT = "  **<b>Точный текст & тире —</b>**\n\n" + "Решение с тестами 😀. " * 9 + "\nКонец  "


@pytest.fixture
async def page():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True, executable_path=os.environ.get("JOBPILOT_TEST_CHROMIUM") or None
        )
        context = await browser.new_context(service_workers="block", accept_downloads=False)
        await context.route("**/*", lambda route: route.abort())
        page = await context.new_page()
        await page.set_content(FIXTURE.read_text())
        page.set_default_timeout(3000)
        try:
            yield page
        finally:
            await context.close()
            await browser.close()


async def set_approved_values(page):
    await page.evaluate(
        """content => {
        document.querySelector('textarea[name="description"]').value = content;
        document.querySelector('.trumbowyg-editor').textContent = content;
        document.querySelector('input[name="price"]').value = '8500';
        document.querySelector('.vs__selected').textContent = '7 дней';
    }""",
        CONTENT,
    )


async def test_full_fill_hidden_textarea_and_exact_local_submission(page):
    await _fill_offer_form(page, CONTENT, 30000, 50000, offer_price=8500, duration_days=7)
    await _verify_approved_form(page, CONTENT, 8500, 7)
    assert await _click_submit_offer_button(page) == "Предложить"
    assert await page.evaluate("window.lastSubmitted") == {
        "content": CONTENT,
        "price": "8500",
        "duration": "7 дней",
    }
    assert await page.evaluate("window.publishedChanges") == ["input", "change"]


async def test_search_query_seven_is_not_selected_duration(page):
    await set_approved_values(page)
    await page.locator(".vs__selected").evaluate("element => element.textContent = '17 дней'")
    await page.locator('input[placeholder="Срок выполнения"]').fill("7")
    with pytest.raises(RuntimeError):
        await _verify_approved_form(page, CONTENT, 8500, 7)
    assert await page.evaluate("window.submitCount") == 0


async def test_changed_visible_editor_cannot_hide_behind_correct_textarea(page):
    await set_approved_values(page)
    await page.locator(".trumbowyg-editor").fill("Changed visible text")
    with pytest.raises(RuntimeError):
        await _verify_approved_form(page, CONTENT, 8500, 7)


@pytest.mark.parametrize("field", ["description", "price", "duration"])
async def test_duplicate_controls_fail_closed(page, field):
    await set_approved_values(page)
    await page.evaluate(
        """field => {
        const selector = {description: 'textarea[name="description"]', price: 'input[name="price"]',
                          duration: 'input[placeholder="Срок выполнения"]'}[field];
        const element = document.querySelector(selector);
        element.parentNode.appendChild(element.cloneNode(true));
    }""",
        field,
    )
    with pytest.raises(RuntimeError):
        await _verify_approved_form(page, CONTENT, 8500, 7)


async def test_named_price_alias_is_supported(page):
    await set_approved_values(page)
    await page.locator('input[name="price"]').evaluate("element => element.name = 'kwork_price'")
    await _verify_approved_form(page, CONTENT, 8500, 7)


@pytest.mark.parametrize("field", ["description", "price", "duration"])
async def test_missing_control_fail_closed(page, field):
    await set_approved_values(page)
    await page.evaluate(
        """field => {
        const selector = {description: 'textarea[name="description"]', price: 'input[name="price"]',
                          duration: 'input[placeholder="Срок выполнения"]'}[field];
        document.querySelector(selector).remove();
    }""",
        field,
    )
    with pytest.raises(RuntimeError):
        await _verify_approved_form(page, CONTENT, 8500, 7)


async def test_only_seventeen_days_never_becomes_seven(page):
    await page.locator('[data-days="7"]').evaluate("element => element.remove()")
    with pytest.raises(RuntimeError, match="отсутствует"):
        await _select_duration(page, 7)
    assert await page.locator(".vs__selected").inner_text() == "1 день"


async def test_specified_form_min_is_checked_before_fill(page):
    await page.locator('input[name="price"]').evaluate(
        "element => element.placeholder = '4 000 - 60 000'"
    )
    with pytest.raises((RuntimeError, ValueError), match="минимум"):
        await _fill_offer_form(page, CONTENT, 20000, 60000, offer_price=1500, duration_days=7)
    assert await page.locator('input[name="price"]').input_value() == "5000"
    assert await page.evaluate("window.submitCount") == 0


async def test_client_side_price_clamp_is_detected_before_submit(page):
    await page.locator('input[name="price"]').evaluate("""element => {
        element.addEventListener('input', () => {element.value = '9000'});
    }""")
    await _fill_offer_form(page, CONTENT, 30000, 50000, offer_price=8500, duration_days=7)
    with pytest.raises(RuntimeError):
        await _verify_approved_form(page, CONTENT, 8500, 7)
    assert await page.evaluate("window.submitCount") == 0


async def test_controls_from_another_form_fail_closed(page):
    await set_approved_values(page)
    await page.evaluate("""() => {
        const other = document.createElement('form');
        document.body.append(other);
        other.append(document.querySelector('input[name="price"]'));
    }""")
    with pytest.raises(RuntimeError, match="different_forms"):
        await _verify_approved_form(page, CONTENT, 8500, 7)


async def test_hidden_quantity_select_does_not_override_duration(page):
    """Kwork keeps the chosen term in duration-select and a hidden v-select at 1."""
    await set_approved_values(page)
    await page.evaluate(
        """() => {
        const form = document.querySelector('form');
        const hidden = document.createElement('div');
        hidden.className = 'v-select';
        hidden.style.display = 'none';
        hidden.innerHTML = '<span class="vs__selected">1</span><input type="search" value="1">';
        form.prepend(hidden);
        const select = form.querySelector('.v-select:not([style*="display"])');
        select.classList.add('duration-select');
        const chip = select.querySelector('.vs__selected');
        chip.textContent = '';
        const option = document.createElement('input');
        option.className = 'duration-select__selected-option';
        option.value = '7 дней';
        chip.append(option);
        select.querySelector('input[placeholder="Срок выполнения"]').value = '';
    }"""
    )
    await _verify_approved_form(page, CONTENT, 8500, 7)


async def test_duplicate_selected_duration_fail_closed(page):
    await set_approved_values(page)
    await page.locator(".vs__selected").evaluate(
        "element => element.after(element.cloneNode(true))"
    )
    with pytest.raises(RuntimeError, match="ambiguous_duration"):
        await _verify_approved_form(page, CONTENT, 8500, 7)


async def test_hidden_editor_fail_closed(page):
    await set_approved_values(page)
    await page.locator(".trumbowyg-editor").evaluate("element => element.style.display = 'none'")
    with pytest.raises(RuntimeError, match="editor_not_visible"):
        await _verify_approved_form(page, CONTENT, 8500, 7)


async def test_hidden_title_trumbowyg_can_be_filled_headless(page):
    title = "Скрытое название — отклик"
    await page.evaluate(
        """() => {
        const box = document.createElement('div');
        box.className = 'trumbowyg-box';
        const extra = document.createElement('div');
        extra.className = 'trumbowyg-editor is-placeholder-mobile';
        extra.setAttribute('placeholder', 'Введите название заказа');
        extra.contentEditable = 'true';
        extra.style.display = 'none';
        const hidden = document.createElement('textarea');
        hidden.name = 'order_title';
        box.append(extra, hidden);
        document.querySelector('form').prepend(box);
    }"""
    )
    await _fill_offer_title(page, title)
    filled = await page.evaluate(
        """() => {
        const editor = document.querySelector('.trumbowyg-editor[placeholder*="название"]');
        const textarea = editor?.closest('.trumbowyg-box')?.querySelector('textarea');
        return {
            editor: (editor?.textContent || '').trim(),
            textarea: (textarea?.value || '').trim(),
        };
    }"""
    )
    assert filled["editor"] == title
    assert filled["textarea"] == title


async def test_approved_title_and_payment_fields_are_filled(page):
    title = "Реализация формы — отклик"
    payment = "Безопасная сделка"
    await page.evaluate(
        """() => {
        const box = document.createElement('div');
        box.className = 'trumbowyg-box';
        const extra = document.createElement('div');
        extra.className = 'trumbowyg-editor';
        extra.setAttribute('placeholder', 'Введите название заказа');
        extra.contentEditable = 'true';
        const hidden = document.createElement('textarea');
        hidden.name = 'order_title';
        hidden.hidden = true;
        box.append(extra, hidden);
        document.querySelector('form').prepend(box);
        const pay = document.createElement('div');
        pay.className = 'offer-payment-type__item';
        pay.textContent = 'Безопасная сделка';
        pay.addEventListener('click', () => pay.classList.add('active'));
        document.querySelector('form').append(pay);
    }"""
    )
    await _fill_offer_form(
        page,
        CONTENT,
        30000,
        50000,
        offer_price=8500,
        duration_days=7,
        offer_title=title,
        payment_type_label=payment,
    )
    await _verify_approved_form(
        page, CONTENT, 8500, 7, offer_title=title, payment_type_label=payment
    )
    assert await page.evaluate("window.paymentClicked") is True


async def test_legacy_safe_deal_selects_new_full_payment_order(page):
    title = "Реализация формы — отклик"
    await page.evaluate(
        """() => {
        const box = document.createElement('div');
        box.className = 'trumbowyg-box';
        const extra = document.createElement('div');
        extra.className = 'trumbowyg-editor';
        extra.setAttribute('placeholder', 'Введите название заказа');
        extra.contentEditable = 'true';
        const hidden = document.createElement('textarea');
        hidden.name = 'order_title';
        hidden.hidden = true;
        box.append(extra, hidden);
        document.querySelector('form').prepend(box);
        const wrap = document.createElement('div');
        wrap.className = 'offer-payment-type';
        wrap.innerHTML = `
            <div class="offer-payment-type__item">
              <div class="offer-payment-type__title">Целиком, когда заказ выполнен</div>
              <div class="offer-payment-type__text">Оплата поступит после успешного завершения всего заказа.</div>
            </div>
            <div class="offer-payment-type__item">
              <div class="offer-payment-type__title">По мере выполнения задач</div>
              <div class="offer-payment-type__text">Оплата поступит частями по мере выполнения согласованных задач.</div>
            </div>`;
        for (const item of wrap.querySelectorAll('.offer-payment-type__item')) {
            item.addEventListener('click', () => {
                wrap.querySelectorAll('.offer-payment-type__item').forEach(node => node.classList.remove('active'));
                item.classList.add('active');
            });
        }
        document.querySelector('form').append(wrap);
    }"""
    )
    await _fill_offer_form(
        page,
        CONTENT,
        30000,
        50000,
        offer_price=8500,
        duration_days=7,
        offer_title=title,
        payment_type_label="Безопасная",
    )
    await _verify_approved_form(
        page, CONTENT, 8500, 7, offer_title=title, payment_type_label="Безопасная"
    )
    selected = await page.locator(".offer-payment-type__item.active").inner_text()
    assert "Целиком, когда заказ выполнен" in selected
    assert "По мере выполнения задач" not in selected
    assert await page.evaluate("window.paymentClicked") is True


@pytest.mark.parametrize("control", ["payment", "title"])
async def test_unapproved_optional_fields_are_not_changed_or_submitted(page, control):
    await page.evaluate("""control => {
        if (control === 'payment') {
            const input = document.createElement('input');
            input.name = 'payment_type';
            input.type = 'hidden';
            document.querySelector('form').append(input);
            return;
        }
        const extra = document.createElement('div');
        extra.className = 'trumbowyg-editor';
        extra.setAttribute('placeholder', 'Введите название заказа');
        extra.contentEditable = 'true';
        extra.textContent = 'Original title';
        document.querySelector('form').append(extra);
    }""", control)
    with pytest.raises(RuntimeError):
        await _fill_offer_form(page, CONTENT, 30000, 50000, offer_price=8500, duration_days=7)
    assert not await page.evaluate('window.paymentClicked || false')
    assert await page.evaluate('window.submitCount') == 0
    if control == "title":
        assert await page.locator('.trumbowyg-editor[placeholder*="название"]').inner_text() == "Original title"


@pytest.mark.parametrize("control", ["payment", "title"])
async def test_optional_fields_added_after_fill_fail_readback(page, control):
    await set_approved_values(page)
    await page.evaluate("""control => {
        const extra = document.createElement(control === 'payment' ? 'input' : 'div');
        if (control === 'payment') {
            extra.name = 'payment_type';
            extra.type = 'hidden';
        } else {
            extra.className = 'trumbowyg-editor';
            if (control === 'title') extra.setAttribute('placeholder', 'Введите название заказа');
        }
        document.querySelector('form').append(extra);
    }""", control)
    with pytest.raises(RuntimeError):
        await _verify_approved_form(page, CONTENT, 8500, 7)


@pytest.mark.parametrize("name", ["payment_type", "paymentType", "title", "kwork_title"])
async def test_named_unapproved_inputs_fail_readback(page, name):
    await set_approved_values(page)
    await page.evaluate("""name => {
        const input = document.createElement('input');
        input.name = name;
        input.type = 'hidden';
        document.querySelector('form').append(input);
    }""", name)
    with pytest.raises(RuntimeError, match="unapproved_optional_control"):
        await _verify_approved_form(page, CONTENT, 8500, 7)


@pytest.mark.parametrize("mismatch", [None, "price", "payment", "title"])
async def test_production_submit_path_obeys_dom_guard(page, monkeypatch, mismatch):
    """Run real fill/readback/click through submit_offer, intercept all navigation locally."""
    from unittest.mock import AsyncMock

    from app.services import kwork_browser

    url = "https://fixture.invalid/new_offer?project=123"
    await page.route(
        "https://fixture.invalid/**",
        lambda route: route.fulfill(status=200, content_type="text/html", body=FIXTURE.read_text()),
    )
    monkeypatch.setattr(kwork_browser, "_offer_form_url", lambda _: url)
    monkeypatch.setattr(kwork_browser, "_check_seller_ready", AsyncMock(return_value=(True, None)))
    monkeypatch.setattr(kwork_browser, "_exchange_lesson_required", AsyncMock(return_value=False))
    monkeypatch.setattr(kwork_browser, "_save_submission_content", lambda *args: None)
    monkeypatch.setattr(page, "wait_for_timeout", AsyncMock())

    async def screenshot(*args):
        if mismatch == "price":
            await page.locator('input[name="price"]').fill("9000")
        elif mismatch in ("payment", "title"):
            await page.evaluate("""control => {
                const input = document.createElement('input');
                input.name = control === 'payment' ? 'payment_type' : 'title';
                input.type = 'hidden';
                document.querySelector('form').append(input);
            }""", mismatch)

    monkeypatch.setattr(kwork_browser, "_save_debug_screenshot", screenshot)

    async def failure(_page, label, error, **kwargs):
        return False, error, {"error_label": label}

    monkeypatch.setattr(kwork_browser, "_fail_offer", failure)
    ok, _, debug = await kwork_browser.submit_offer(
        page, "https://fixture.invalid/projects/123", CONTENT, offer_price=8500, duration_days=7
    )
    assert not ok  # Local HTML has no marketplace receipt; never a live delivery assertion.
    assert await page.evaluate("window.submitCount") == (0 if mismatch else 1)
    assert debug["error_label"] == ("approved_form_mismatch" if mismatch else "stayed_on_form")


async def test_submit_button_must_be_unique_in_approved_form(page):
    await set_approved_values(page)
    await page.evaluate("document.querySelector('form').append(document.querySelector('button').cloneNode(true))")
    assert await _click_submit_offer_button(page) is None
    assert await page.evaluate('window.submitCount') == 0


async def test_submit_ignores_button_from_unrelated_form(page):
    await set_approved_values(page)
    await page.evaluate("""() => {
        const other = document.createElement('form');
        other.innerHTML = '<button>Предложить</button>';
        document.body.prepend(other);
    }""")
    assert await _click_submit_offer_button(page) == 'Предложить'
    assert await page.evaluate('window.submitCount') == 1


async def test_hidden_price_cannot_authorize_submission(page):
    await set_approved_values(page)
    await page.locator('input[name="price"]').evaluate("el => el.type = 'hidden'")
    with pytest.raises(RuntimeError):
        await _verify_approved_form(page, CONTENT, 8500, 7)


async def _install_late_payment_cards(page):
    """Kwork reveals payment cards only after the offer price is entered."""
    await page.evaluate(
        """() => {
        const price = document.querySelector('input[name="price"]');
        const reveal = () => {
            if (document.querySelector('.offer-payment-type__item')) return;
            const wrap = document.createElement('div');
            wrap.className = 'offer-payment-type';
            wrap.innerHTML = `
                <div class="offer-payment-type__header">Желаемый порядок оплаты</div>
                <div class="offer-payment-type__item">
                  <div class="offer-payment-type__title">Целиком, когда заказ выполнен</div>
                  <div class="offer-payment-type__text">Оплата поступит после успешного завершения всего заказа.</div>
                </div>
                <div class="offer-payment-type__item">
                  <div class="offer-payment-type__title">По мере выполнения задач</div>
                  <div class="offer-payment-type__text">Оплата поступит частями по мере выполнения согласованных задач.</div>
                </div>`;
            for (const item of wrap.querySelectorAll('.offer-payment-type__item')) {
                item.addEventListener('click', () => {
                    wrap.querySelectorAll('.offer-payment-type__item').forEach(
                        (node) => node.classList.remove('active')
                    );
                    item.classList.add('active');
                    if (!document.querySelector('.trumbowyg-editor[placeholder*="название"]')) {
                        const box = document.createElement('div');
                        box.className = 'trumbowyg-box';
                        const editor = document.createElement('div');
                        editor.className = 'trumbowyg-editor';
                        editor.setAttribute('placeholder', 'Введите название заказа');
                        editor.contentEditable = 'true';
                        const hidden = document.createElement('textarea');
                        hidden.name = 'name';
                        hidden.hidden = true;
                        box.append(editor, hidden);
                        document.querySelector('form').append(box);
                    }
                });
            }
            document.querySelector('form').append(wrap);
        };
        price.addEventListener('input', reveal);
        price.addEventListener('change', reveal);
    }"""
    )


async def test_payment_cards_revealed_after_price_are_selected(page):
    title = "Автоответы на отзывы Озон"
    await _install_late_payment_cards(page)
    await _fill_offer_form(
        page,
        CONTENT,
        30000,
        50000,
        offer_price=8500,
        duration_days=7,
        offer_title=title,
        payment_type_label="Безопасная",
    )
    selected = page.locator(".offer-payment-type__item.active")
    assert await selected.count() == 1
    assert "Целиком, когда заказ выполнен" in await selected.inner_text()
    await _verify_approved_form(
        page, CONTENT, 8500, 7, offer_title=title, payment_type_label="Безопасная"
    )


async def test_unselected_payment_cards_fail_readback(page):
    await set_approved_values(page)
    await page.evaluate(
        """() => {
        const wrap = document.createElement('div');
        wrap.className = 'offer-payment-type';
        wrap.innerHTML = `
            <div class="offer-payment-type__item">Целиком, когда заказ выполнен</div>
            <div class="offer-payment-type__item">По мере выполнения задач</div>`;
        document.querySelector('form').append(wrap);
    }"""
    )
    with pytest.raises(RuntimeError, match="payment_mismatch"):
        await _verify_approved_form(
            page, CONTENT, 8500, 7, payment_type_label="Безопасная"
        )


async def test_visible_payment_order_error_is_collected(page):
    await page.evaluate(
        """() => {
        const error = document.createElement('div');
        error.textContent = 'Выберите желаемый порядок оплаты – целиком или по частям';
        document.body.append(error);
    }"""
    )
    errors = await _collect_visible_form_errors(page)
    assert any("порядок оплаты" in error.lower() for error in errors)
