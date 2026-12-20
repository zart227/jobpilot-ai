from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services.upwork_browser import classify_upwork_proposal_presence

RENDER_SUBMITTED_BODY = (
    "Senior Node.js, PostgreSQL & Render.com Expert Needed for Deployment Troubleshooting "
    "You have already submitted a proposal. View Proposal"
)
KAFKA_OPEN_BODY = (
    "Backend Engineer, Kafka and Python (Hiring Today) Posted 2 days ago Worldwide "
    "Send a proposal for: 26 Connects Available Connects: 112"
)


def test_classify_upwork_proposal_presence_detects_submitted_job() -> None:
    assert classify_upwork_proposal_presence(RENDER_SUBMITTED_BODY) == "submitted"


def test_classify_upwork_proposal_presence_detects_open_unsent_job() -> None:
    assert classify_upwork_proposal_presence(KAFKA_OPEN_BODY) == "not_submitted"


def test_classify_upwork_proposal_presence_stays_unknown_without_markers() -> None:
    assert classify_upwork_proposal_presence("Attention Required Cloudflare") == "unknown"


@pytest.mark.asyncio
async def test_upwork_reconcile_confirms_submitted_proposal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import send_attempt_reconcile as reconcile

    attempt_id = uuid4()
    job = SimpleNamespace(platform="upwork", url="https://www.upwork.com/jobs/~01")
    attempt = SimpleNamespace(
        id=attempt_id,
        kind="proposal",
        status="unknown_result",
        job_id=uuid4(),
        platform_response={"dry_run": False},
    )
    confirmed = AsyncMock(return_value=True)
    monkeypatch.setattr(reconcile, "probe_upwork_proposal_presence", AsyncMock(return_value="submitted"))
    monkeypatch.setattr(reconcile, "_confirm_reconciled_send", confirmed)

    outcome = await reconcile._reconcile_upwork_proposal(attempt, job, SimpleNamespace(platform_dry_run=False))

    assert outcome == "confirmed"
    confirmed.assert_awaited_once()


@pytest.mark.asyncio
async def test_upwork_reconcile_releases_retry_when_proposal_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import send_attempt_reconcile as reconcile

    attempt_id = uuid4()
    job = SimpleNamespace(platform="upwork", url="https://www.upwork.com/jobs/~02")
    attempt = SimpleNamespace(
        id=attempt_id,
        kind="proposal",
        status="unknown_result",
        job_id=uuid4(),
        platform_response={"dry_run": False},
    )
    released = AsyncMock(return_value=True)
    monkeypatch.setattr(
        reconcile,
        "probe_upwork_proposal_presence",
        AsyncMock(return_value="not_submitted"),
    )
    monkeypatch.setattr(reconcile, "_mark_unknown_proposal_absent", released)

    outcome = await reconcile._reconcile_upwork_proposal(attempt, job, SimpleNamespace(platform_dry_run=False))

    assert outcome == "not_found"
    released.assert_awaited_once()
