"""Quota failures must be requeueable after the provider recovers."""

from types import SimpleNamespace
from uuid import uuid4

from app.services.job_closed import JOB_CLOSED, JOB_OPEN, JOB_UNKNOWN, classify_job_availability
from app.services.job_processing import decide_quota_recovery, job_eligible_for_quota_requeue


def _job(**overrides):
    data = {
        "id": uuid4(),
        "status": "permanent_error",
        "processing_error_type": "permanent",
        "processing_claim_token": None,
        "raw_data": {"last_processing_error_kind": "quota"},
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def test_quota_permanent_job_without_delivery_is_requeueable() -> None:
    assert job_eligible_for_quota_requeue(_job(), has_proposal=False, has_send_attempt=False)


def test_quota_requeue_rejects_closed_delivery_and_other_permanent_errors() -> None:
    assert not job_eligible_for_quota_requeue(
        _job(), has_proposal=False, has_send_attempt=False, closed=True
    )
    assert not job_eligible_for_quota_requeue(_job(), has_proposal=True, has_send_attempt=False)
    assert not job_eligible_for_quota_requeue(_job(), has_proposal=False, has_send_attempt=True)
    assert not job_eligible_for_quota_requeue(
        _job(processing_error_type="retry_exhausted"),
        has_proposal=False,
        has_send_attempt=False,
    )
    assert not job_eligible_for_quota_requeue(
        _job(raw_data={"last_processing_error_kind": "auth"}),
        has_proposal=False,
        has_send_attempt=False,
    )
    assert not job_eligible_for_quota_requeue(
        _job(processing_claim_token=uuid4()),
        has_proposal=False,
        has_send_attempt=False,
    )


def test_classify_job_availability_from_platform_pages() -> None:
    assert classify_job_availability("upwork", "This job is no longer available.") == JOB_CLOSED
    assert classify_job_availability(
        "upwork",
        "Access denied This job is private. Only freelancers invited by the client can view it.",
    ) == JOB_CLOSED
    assert classify_job_availability("upwork", "Apply Now Submit a proposal for this job") == JOB_OPEN
    assert classify_job_availability("upwork", "Send a proposal for: 23 Connects") == JOB_OPEN
    assert classify_job_availability("kwork", "Исполнитель уже выбран") == JOB_CLOSED
    assert classify_job_availability("kwork", "Предложить услугу Описание заказа") == JOB_OPEN
    assert classify_job_availability("kwork", "Биржа проектов") == JOB_UNKNOWN
    assert classify_job_availability("fl_ru", "Отклики не принимаются") == JOB_CLOSED
    assert classify_job_availability("weblancer", "Выбранный исполнитель Статус Завершён") == JOB_CLOSED


def test_quota_recovery_checks_closed_before_requeue() -> None:
    job = _job()
    assert decide_quota_recovery(
        job, closed_status=JOB_OPEN, has_proposal=False, has_send_attempt=False
    ) == "requeue"
    assert decide_quota_recovery(
        job, closed_status=JOB_CLOSED, has_proposal=False, has_send_attempt=False
    ) == "filter_closed"
    assert decide_quota_recovery(
        job, closed_status=JOB_UNKNOWN, has_proposal=False, has_send_attempt=False
    ) == "defer"
