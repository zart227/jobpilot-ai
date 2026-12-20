import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.filter_agent import FilterAgent
from app.llm.call_usage import LLMCallUsage
from app.schemas.job import NormalizedJob
from app.scrapers.upwork import (
    merge_upwork_search_jobs,
    parse_upwork_experience_level,
    parse_upwork_qualifications,
    upwork_search_urls_from_settings,
)
from app.services.opportunity_policy import upwork_qualification_rejection

QUALIFICATIONS_TEXT = """
Preferred qualifications
Talent type: Independent
Job Success Score: At least 90%
English level: Fluent
Hours billed: 100+
Amount earned: $1K+
Location: United States
"""


def test_parse_upwork_qualifications_reads_preferred_block():
    parsed = parse_upwork_qualifications(QUALIFICATIONS_TEXT)
    assert parsed["talent_type"] == "independent"
    assert parsed["job_success_min"] == 90
    assert parsed["english_level"] == "fluent"
    assert parsed["hours_billed_min"] == 100
    assert parsed["earnings_min_usd"] == 1000
    assert parsed["location"] == "United States"


def test_parse_upwork_qualifications_ignores_missing_block():
    assert parse_upwork_qualifications("About the client\nPayment method verified") == {}


def test_parse_upwork_experience_level_from_job_tile():
    assert parse_upwork_experience_level("Hourly: $20.00 - $40.00\nExpert\nEst. time:") == "expert"
    assert parse_upwork_experience_level("Fixed-price\nEntry level") == "entry"


def test_qualification_rejection_requires_known_profile_mismatch():
    job = {
        "platform": "upwork",
        "preferred_qualifications": parse_upwork_qualifications(QUALIFICATIONS_TEXT),
    }
    profile = SimpleNamespace(
        upwork_developer_talent_type="independent",
        upwork_developer_job_success=80.0,
        upwork_developer_hours_billed=20.0,
        upwork_developer_earnings_usd=200.0,
        upwork_developer_english="conversational",
        upwork_developer_location="Russia",
    )
    reason = upwork_qualification_rejection(job, profile)
    assert reason is not None
    assert "Job Success Score" in reason


def test_qualification_rejection_skips_unknown_profile_metrics():
    job = {
        "platform": "upwork",
        "preferred_qualifications": {"job_success_min": 90},
    }
    profile = SimpleNamespace(
        upwork_developer_talent_type="independent",
        upwork_developer_job_success=None,
        upwork_developer_hours_billed=None,
        upwork_developer_earnings_usd=None,
        upwork_developer_english="",
        upwork_developer_location="",
    )
    assert upwork_qualification_rejection(job, profile) is None


def test_qualification_rejection_accepts_matching_profile():
    job = {
        "platform": "upwork",
        "preferred_qualifications": parse_upwork_qualifications(QUALIFICATIONS_TEXT),
    }
    profile = SimpleNamespace(
        upwork_developer_talent_type="independent",
        upwork_developer_job_success=95.0,
        upwork_developer_hours_billed=250.0,
        upwork_developer_earnings_usd=5000.0,
        upwork_developer_english="fluent",
        upwork_developer_location="United States",
    )
    assert upwork_qualification_rejection(job, profile) is None


def test_upwork_search_urls_prefer_web_stack_queries():
    settings = SimpleNamespace(
        upwork_search_url="https://www.upwork.com/nx/search/jobs/?q=node.js",
        upwork_search_urls=(
            "https://www.upwork.com/nx/search/jobs/?q=node.js,"
            "https://www.upwork.com/nx/search/jobs/?q=python,"
            "https://www.upwork.com/nx/search/jobs/?q=php,"
            "https://www.upwork.com/nx/search/jobs/?q=vue,"
            "https://www.upwork.com/nx/search/jobs/?q=react,"
            "https://www.upwork.com/nx/search/jobs/?q=javascript,"
            "https://www.upwork.com/nx/search/jobs/?q=typescript"
        ),
    )
    urls = upwork_search_urls_from_settings(settings)
    joined = ",".join(urls)
    assert "golang" not in joined
    assert "c%23" not in joined
    assert "q=vue" in joined
    assert "q=react" in joined
    assert "q=javascript" in joined
    assert "q=typescript" in joined


def _job(external_id: str) -> NormalizedJob:
    return NormalizedJob(
        platform="upwork",
        external_id=external_id,
        title=external_id,
        description=external_id,
    )


def test_merge_upwork_search_jobs_round_robins_queries():
    merged = merge_upwork_search_jobs(
        [
            [_job("node-1"), _job("node-2"), _job("node-3")],
            [_job("react-1"), _job("react-2")],
            [_job("vue-1")],
        ],
        limit=4,
    )
    assert [job.external_id for job in merged] == ["node-1", "react-1", "vue-1", "node-2"]


@pytest.mark.asyncio
async def test_upwork_filter_keeps_specific_scope_rejection_reason():
    agent = FilterAgent.__new__(FilterAgent)
    agent._settings = SimpleNamespace(
        review_first_mode=True,
        review_max_hours=4,
        review_max_calendar_days=7,
        client_min_rating=4.8,
        client_min_paid_orders=1,
        upwork_client_min_total_spent=50.0,
        upwork_client_min_hire_percent=50.0,
        developer_skills="React",
        developer_name="Dev",
        developer_excluded_skills="",
        developer_hourly_rate=12,
        developer_bio="",
        upwork_developer_name="Dev",
        upwork_developer_skills="React",
        upwork_developer_hourly_rate=12,
        upwork_developer_bio="",
        upwork_developer_talent_type="independent",
        upwork_developer_job_success=None,
        upwork_developer_hours_billed=None,
        upwork_developer_earnings_usd=None,
        upwork_developer_english="",
        upwork_developer_location="",
    )
    agent._excluded = []
    agent._llm = SimpleNamespace(
        complete=AsyncMock(
            return_value=json.dumps(
                {
                    "relevant": True,
                    "reason": "Need a full marketplace rebuild over several weeks",
                    "estimated_hours": 20,
                    "estimated_calendar_days": 14,
                    "scope_clear": True,
                    "complexity": "complex",
                    "task_summary_ru": "Большая сборка маркетплейса",
                }
            )
        ),
        consume_last_call_usage=lambda: LLMCallUsage(
            resolved_model="mock", provider_kind="mock"
        ),
    )
    result = await agent.run(
        {
            "job_data": {
                "platform": "upwork",
                "title": "Build marketplace",
                "description": "Need a full marketplace",
                "client_stats_source": "upwork_job_detail_v1",
                "client_payment_verified": True,
                "client_rating": 5.0,
                "client_total_spent_usd": 1000.0,
                "client_completed_paid_orders": 3,
                "client_hire_percent": 80,
            }
        }
    )
    assert result["is_relevant"] is False
    assert "marketplace rebuild" in result["relevance_reason"]
    assert result["relevance_reason"] != (
        "Не подтверждены простой объём, цена, срок до 7 дней и трудозатраты до 4 рабочих часов"
    )
