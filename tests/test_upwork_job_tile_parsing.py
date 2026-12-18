from app.scrapers.upwork import (
    parse_upwork_budget,
    parse_upwork_client_detail,
    parse_upwork_client_stats,
)
from app.services.opportunity_policy import client_rejection


def test_upwork_client_stats_parse_k_suffix_and_payment():
    stats = parse_upwork_client_stats(
        "Verified\nPayment verified\nRating is 5.0 out of 5.\n5.0\n$10K+\nspent\nLocation\nUnited States"
    )
    assert stats == {
        "rating": 5.0,
        "payment_verified": True,
        "total_spent_usd": 10000.0,
    }


def test_upwork_client_stats_reject_unverified_and_zero_rating():
    stats = parse_upwork_client_stats(
        "Unverified\nPayment unverified\nRating is 0 out of 5.\n0\n$0\nspent\nLocation\nGermany"
    )
    assert stats == {
        "rating": 0.0,
        "payment_verified": False,
        "total_spent_usd": 0.0,
    }


def test_upwork_budget_parses_fixed_and_hourly():
    assert parse_upwork_budget("Fixed price\nExpert\nEst. budget:\n$250.00") == (
        250.0,
        250.0,
        "USD",
    )
    assert parse_upwork_budget("Hourly: $10.00 - $20.00") == (10.0, 20.0, "USD")


def test_upwork_client_detail_parses_hire_rate_and_history():
    detail = parse_upwork_client_detail(
        "About the client\n"
        "Payment method verified\n"
        "Phone number verified\n"
        "5.00 of 17 reviews\n"
        "United Kingdom\n"
        "11 jobs posted\n"
        "100% hire rate, 1 open job\n"
        "$4.9K total spent\n"
        "20 hires, 1 active\n"
    )
    assert detail == {
        "payment_verified": True,
        "phone_verified": True,
        "rating": 5.0,
        "reviews_count": 17,
        "jobs_posted": 11,
        "hire_percent": 100,
        "open_jobs": 1,
        "total_spent_usd": 4900.0,
        "hires": 20,
        "active_hires": 1,
    }


def test_upwork_client_rejection_requires_verified_proven_buyer():
    job = {
        "platform": "upwork",
        "client_stats_source": "upwork_job_tile_v1",
        "client_payment_verified": True,
        "client_rating": 5.0,
        "client_total_spent_usd": 10000.0,
        "client_completed_paid_orders": 1,
    }
    assert client_rejection(job, 4.8, 1, 50.0) is None
    assert client_rejection(
        {**job, "client_payment_verified": False}, 4.8, 1, 50.0
    )
    assert client_rejection(
        {**job, "client_total_spent_usd": 0.0}, 4.8, 1, 50.0
    )
    assert client_rejection(
        {**job, "client_hire_percent": 20}, 4.8, 1, 50.0, 50.0
    )
