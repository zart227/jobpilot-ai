"""Offline DOM check for Upwork invalid-field extraction.

Opt in with JOBPILOT_BROWSER_TESTS=1. The fixture never loads Upwork.
"""

import os
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from app.services.upwork_browser import (
    _collect_upwork_invalid_fields,
    format_upwork_invalid_field_lines,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("JOBPILOT_BROWSER_TESTS") != "1",
    reason="explicit offline Chromium opt-in required",
)
FIXTURE = Path(__file__).parent / "fixtures" / "upwork" / "proposal_form_errors.html"


@pytest.fixture
async def page():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True,
            executable_path=os.environ.get("JOBPILOT_TEST_CHROMIUM") or None,
        )
        context = await browser.new_context()
        await context.route("**/*", lambda route: route.abort())
        tab = await context.new_page()
        await tab.set_content(FIXTURE.read_text(encoding="utf-8"))
        tab.set_default_timeout(3000)
        try:
            yield tab
        finally:
            await context.close()
            await browser.close()


async def test_invalid_fields_name_rate_controls_and_skip_cover_letter(page):
    fields = await _collect_upwork_invalid_fields(page)
    lines = format_upwork_invalid_field_lines(fields)
    joined = "\n".join(lines)
    ids = {item["id"] for item in fields}

    assert "rate-frequency" in ids
    assert "step-rate" in ids
    assert "cover" not in ids
    assert "coverLetter" not in ids
    assert "duration" not in ids
    assert "hidden-frequency" not in ids
    assert "Schedule a rate increase: всё ещё Select a frequency" in joined
    assert "1515" in joined
    assert "Less than 1 month" not in joined
    assert "Long proposal" not in joined
    assert "Select a secret" not in joined
