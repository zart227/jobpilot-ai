from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services.kwork_browser import classify_kwork_proposal_presence

OPEN_BODY = (
    "Автоответы на отзывы Озон Желаемый бюджет: до 4 000 ₽ "
    "Оставить отзыв Предложить услугу"
)
SUBMITTED_BODY = (
    "Автоответы на отзывы Озон Ваше предложение Редактировать предложение"
)


def test_classify_kwork_proposal_presence_detects_open_unsent_job() -> None:
    assert classify_kwork_proposal_presence(OPEN_BODY) == "not_submitted"


def test_classify_kwork_proposal_presence_detects_existing_offer() -> None:
    assert classify_kwork_proposal_presence(SUBMITTED_BODY) == "submitted"


def test_classify_kwork_proposal_presence_stays_unknown_without_markers() -> None:
    assert classify_kwork_proposal_presence("Доступ заблокирован") == "unknown"


@pytest.mark.asyncio
async def test_kwork_reconcile_releases_retry_when_offer_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import send_attempt_reconcile as reconcile

    attempt_id = uuid4()
    job = SimpleNamespace(platform="kwork", url="https://kwork.ru/projects/3280007")
    attempt = SimpleNamespace(
        id=attempt_id,
        kind="proposal",
        status="unknown_result",
        job_id=uuid4(),
        platform_response={"dry_run": False, "error_label": "stayed_on_form"},
    )
    released = AsyncMock(return_value=True)
    monkeypatch.setattr(
        reconcile,
        "probe_kwork_proposal_presence",
        AsyncMock(return_value="not_submitted"),
    )
    monkeypatch.setattr(reconcile, "_mark_unknown_proposal_absent", released)

    outcome = await reconcile._reconcile_kwork_proposal(
        attempt, job, SimpleNamespace(platform_dry_run=False)
    )

    assert outcome == "not_found"
    released.assert_awaited_once()


@pytest.mark.asyncio
async def test_kwork_reconcile_does_not_confirm_from_page_presence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import send_attempt_reconcile as reconcile

    attempt = SimpleNamespace(
        id=uuid4(),
        kind="proposal",
        status="unknown_result",
        job_id=uuid4(),
        platform_response={"dry_run": False},
    )
    job = SimpleNamespace(platform="kwork", url="https://kwork.ru/projects/3280007")
    confirmed = AsyncMock(return_value=True)
    monkeypatch.setattr(
        reconcile,
        "probe_kwork_proposal_presence",
        AsyncMock(return_value="submitted"),
    )
    monkeypatch.setattr(reconcile, "_confirm_reconciled_send", confirmed)

    outcome = await reconcile._reconcile_kwork_proposal(
        attempt, job, SimpleNamespace(platform_dry_run=False)
    )

    assert outcome == "inconclusive"
    confirmed.assert_not_awaited()
