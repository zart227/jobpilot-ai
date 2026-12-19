from __future__ import annotations

import pytest

from app.services.upwork_browser import (
    _submit_proposal,
    _upwork_order_closed_in_body,
    is_upwork_order_closed_error,
)

CLOSED_JOB_URL = (
    "https://www.upwork.com/jobs/Problem-with-the-web-forms-website_"
    "~022133262434298852222/"
)
CLOSED_JOB_BODY = (
    "Problem with the web forms on my website - Web Development "
    "This job is no longer available. "
    "Problem with the web forms on my website Posted 3 days ago"
)
OPEN_JOB_BODY = (
    "Fix One Full-Stack Frontend-to-Backend Bug Apply Now "
    "Submit a proposal for this job"
)
PRIVATE_JOB_BODY = (
    "Search Home Messages Opportunities Contracts Finances Uma undefined "
    "Access denied This job is private. Only freelancers invited by the client can view it."
)


class _FakeLocator:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    @property
    def first(self) -> _FakeLocator:
        return self

    async def count(self) -> int:
        return 0

    async def is_visible(self) -> bool:
        return False

    async def click(self, timeout: int = 5000) -> None:
        self._page.clicks.append("apply")
        raise AssertionError("closed Upwork job must not click Apply")


class _FakePage:
    def __init__(self, body: str, url: str = CLOSED_JOB_URL) -> None:
        self.url = url
        self._body = body
        self.clicks: list[str] = []

    async def goto(self, url: str, wait_until: str | None = None, timeout: int = 0) -> None:
        self.url = url

    async def wait_for_timeout(self, timeout_ms: int) -> None:
        return None

    async def title(self) -> str:
        return "Problem with the web forms on my website"

    async def inner_text(self, selector: str) -> str:
        return self._body

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self)


@pytest.mark.asyncio
async def test_submit_proposal_reports_closed_upwork_job() -> None:
    page = _FakePage(CLOSED_JOB_BODY)

    success, error, debug = await _submit_proposal(page, CLOSED_JOB_URL, "cover letter")

    assert success is False
    assert error is not None
    assert "закрыт" in error.lower()
    assert "upwork" in error.lower()
    assert "кнопка отклика" not in error.lower()
    assert debug["error_label"] == "order_closed"
    assert page.clicks == []


@pytest.mark.asyncio
async def test_submit_proposal_keeps_missing_apply_error_for_open_job() -> None:
    page = _FakePage(OPEN_JOB_BODY, url="https://www.upwork.com/jobs/Open-Job_~01/")

    success, error, debug = await _submit_proposal(
        page,
        "https://www.upwork.com/jobs/Open-Job_~01/",
        "cover letter",
    )

    assert success is False
    assert error == "Не найдена кнопка отклика на Upwork"
    assert debug["error_label"] == "apply_button_missing"


def test_private_upwork_job_counts_as_closed() -> None:
    assert _upwork_order_closed_in_body(PRIVATE_JOB_BODY)
    assert is_upwork_order_closed_error("This job is private")
    assert not _upwork_order_closed_in_body(OPEN_JOB_BODY)
