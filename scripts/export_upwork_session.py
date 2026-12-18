"""Export Upwork browser session for headless automation.

Usage:
    python scripts/export_upwork_session.py [output_path]

Default output: data/upwork_session.json

A visible Chromium window opens. Log in to Upwork manually, then press Enter
to save cookies/localStorage to a Playwright storage state file.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from playwright.async_api import async_playwright

from app.services.upwork_browser import LOGIN_URL, VERIFY_URL
from app.utils.storage_state import save_browser_storage_state

DEFAULT_OUTPUT = Path("data/upwork_session.json")


async def _has_auth_cookies(context) -> bool:
    cookies = await context.cookies("https://www.upwork.com")
    return bool(
        {"auth_session", "master_access_token"}
        & {str(cookie.get("name", "")) for cookie in cookies}
    )


async def main() -> None:
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUTPUT
    output.parent.mkdir(parents=True, exist_ok=True)
    if not os.access(output.parent, os.W_OK | os.X_OK):
        print(f"Ошибка: нет прав на запись в {output.parent.resolve()}")
        sys.exit(1)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False)
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900},
            locale="en-US",
        )
        page = await context.new_page()
        await page.goto(LOGIN_URL, wait_until="domcontentloaded")

        print()
        print("=" * 60)
        print("1. В открывшемся окне войдите на Upwork.")
        print("2. Пройдите проверку входа / капчу, если появится.")
        print(f"3. Откройте {VERIFY_URL} и убедитесь, что вы авторизованы.")
        print("4. Вернитесь сюда и нажмите Enter для сохранения сессии.")
        print("=" * 60)
        input()

        if not await _has_auth_cookies(context):
            print("Ошибка: не найдены cookies авторизации Upwork. Сессия не сохранена.")
            await browser.close()
            sys.exit(1)

        await save_browser_storage_state(context, output)
        await browser.close()

    print(f"Сессия сохранена: {output.resolve()}")
    print()
    print("Добавьте в .env:")
    print("UPWORK_STORAGE_STATE=/app/data/upwork_session.json")
    print()
    print("Перезапустите сервисы, которые работают с Upwork.")


if __name__ == "__main__":
    asyncio.run(main())
