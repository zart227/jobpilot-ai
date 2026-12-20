from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.scrapers.base import BaseScraper
from app.scrapers.upwork import UpworkScraper
from app.services.upwork_browser import _read_api_context, wait_for_api_context


class _FakeContext:
    def __init__(self, cookies: list[dict[str, str]]) -> None:
        self._cookies = cookies

    async def cookies(self, url: str) -> list[dict[str, str]]:
        assert "upwork.com" in url
        return list(self._cookies)


class _FakePage:
    def __init__(
        self,
        *,
        evaluate_result: dict[str, str],
        cookies: list[dict[str, str]],
    ) -> None:
        self.context = _FakeContext(cookies)
        self._evaluate_result = evaluate_result

    async def evaluate(self, script: str, *args: object) -> dict[str, str]:
        return dict(self._evaluate_result)

    async def wait_for_timeout(self, timeout_ms: int) -> None:
        return None


@pytest.mark.asyncio
async def test_api_context_reads_httponly_user_uid_from_browser_cookies() -> None:
    page = _FakePage(
        evaluate_result={"token": "tok", "orgId": "org-from-js", "userId": ""},
        cookies=[
            {"name": "current_organization_uid", "value": "org-1"},
            {"name": "user_uid", "value": "user-1"},
        ],
    )

    context = await _read_api_context(page)

    assert context["token"] == "tok"
    assert context["orgId"] == "org-1"
    assert context["userId"] == "user-1"


@pytest.mark.asyncio
async def test_wait_for_api_context_succeeds_when_user_uid_is_httponly() -> None:
    page = _FakePage(
        evaluate_result={"token": "tok", "orgId": "", "userId": ""},
        cookies=[
            {"name": "current_organization_uid", "value": "org-1"},
            {"name": "user_uid", "value": "user-1"},
        ],
    )

    context = await wait_for_api_context(page, timeout_ms=0)

    assert context == {"token": "tok", "orgId": "org-1", "userId": "user-1"}


@pytest.mark.asyncio
async def test_upwork_scraper_closes_browser_through_upwork_cdp_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scraper = UpworkScraper()
    page = SimpleNamespace(goto=AsyncMock(side_effect=RuntimeError("stop scrape")))
    playwright = object()
    browser = object()
    closed = {"upwork": 0, "base": 0}

    async def fake_launch(self: UpworkScraper, proxy: str | None = None):
        return playwright, browser, page

    async def fake_upwork_close(pw: object, br: object) -> None:
        closed["upwork"] += 1

    async def fake_base_close(self: BaseScraper, pw: object, br: object) -> None:
        closed["base"] += 1

    monkeypatch.setattr(UpworkScraper, "_launch_browser", fake_launch)
    monkeypatch.setattr(BaseScraper, "_close_browser", fake_base_close)
    monkeypatch.setattr(
        "app.services.upwork_browser.close_browser",
        fake_upwork_close,
    )
    monkeypatch.setattr(
        "app.services.upwork_browser.upwork_browser_proxy_candidates",
        lambda settings: [None],
    )

    jobs = await scraper.scrape()

    assert jobs == []
    assert closed["upwork"] == 1
    assert closed["base"] == 0


@pytest.mark.asyncio
async def test_upwork_cdp_lock_serializes_overlapping_sessions(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import upwork_browser

    monkeypatch.setattr(upwork_browser, "_cdp_lock_path", lambda: tmp_path / "upwork_cdp.lock")
    order: list[str] = []

    async def session(name: str) -> None:
        await upwork_browser.acquire_upwork_cdp_lock()
        try:
            order.append(f"{name}-start")
            await asyncio.sleep(0.05)
            order.append(f"{name}-end")
        finally:
            await upwork_browser.release_upwork_cdp_lock()

    await asyncio.gather(session("a"), session("b"))

    assert order in (
        ["a-start", "a-end", "b-start", "b-end"],
        ["b-start", "b-end", "a-start", "a-end"],
    )


@pytest.mark.asyncio
async def test_upwork_cdp_lock_writes_busy_marker_for_host_watchdog(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import upwork_browser

    lock_path = tmp_path / "upwork_cdp.lock"
    busy_path = tmp_path / "upwork_cdp.busy"
    monkeypatch.setattr(upwork_browser, "_cdp_lock_path", lambda: lock_path)

    await upwork_browser.acquire_upwork_cdp_lock()
    try:
        assert busy_path.is_file()
    finally:
        await upwork_browser.release_upwork_cdp_lock()

    assert not busy_path.exists()


class _FakeCdpPage:
    def __init__(self, context: _FakeCdpContext, url: str = "https://www.upwork.com/") -> None:
        self.context = context
        self.url = url
        self.closed = False
        self.goto_urls: list[str] = []

    def is_closed(self) -> bool:
        return self.closed

    async def close(self) -> None:
        self.closed = True
        if self in self.context.pages:
            self.context.pages.remove(self)

    async def goto(self, url: str, **kwargs: object) -> None:
        self.url = url
        self.goto_urls.append(url)


class _FakeCdpContext:
    def __init__(self) -> None:
        self.pages: list[_FakeCdpPage] = []

    async def new_page(self) -> _FakeCdpPage:
        page = _FakeCdpPage(self, url="about:blank")
        self.pages.append(page)
        return page


class _FakeCdpBrowser:
    def __init__(self, context: _FakeCdpContext) -> None:
        self.contexts = [context]


@pytest.mark.asyncio
async def test_cdp_cleanup_keeps_last_chrome_tab_open() -> None:
    from app.services import upwork_browser

    context = _FakeCdpContext()
    keeper = _FakeCdpPage(context, url="https://www.upwork.com/nx/s/find-work/")
    worker = _FakeCdpPage(context, url="https://www.upwork.com/jobs/example")
    context.pages.extend([keeper, worker])
    browser = _FakeCdpBrowser(context)
    upwork_browser._CDP_PAGES[id(browser)] = [worker]

    await upwork_browser._close_tracked_cdp_pages(browser)

    assert worker.closed is True
    assert keeper.closed is False
    assert context.pages == [keeper]


@pytest.mark.asyncio
async def test_cdp_cleanup_does_not_close_the_last_chrome_tab() -> None:
    from app.services import upwork_browser

    context = _FakeCdpContext()
    last_page = _FakeCdpPage(context, url="https://www.upwork.com/jobs/example")
    context.pages.append(last_page)
    browser = _FakeCdpBrowser(context)
    upwork_browser._CDP_PAGES[id(browser)] = [last_page]

    await upwork_browser._close_tracked_cdp_pages(browser)

    assert last_page.closed is False
    assert context.pages == [last_page]
    assert last_page.url == "about:blank"
