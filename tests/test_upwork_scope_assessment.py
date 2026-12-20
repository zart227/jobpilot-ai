from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.filter_agent import FilterAgent
from app.llm.call_usage import LLMCallUsage


def _settings(**updates):
    values = {
        "review_first_mode": True,
        "review_max_hours": 8,
        "review_max_calendar_days": 7,
        "client_min_rating": 4.8,
        "client_min_paid_orders": 1,
        "upwork_client_min_total_spent": 50.0,
        "upwork_client_min_hire_percent": 50.0,
        "developer_skills": "React",
        "developer_name": "Dev",
        "developer_excluded_skills": "",
        "developer_hourly_rate": 12,
        "developer_bio": "",
        "upwork_developer_name": "Dev",
        "upwork_developer_skills": "React",
        "upwork_developer_hourly_rate": 12,
        "upwork_developer_bio": "",
        "upwork_developer_talent_type": "independent",
        "upwork_developer_job_success": None,
        "upwork_developer_hours_billed": None,
        "upwork_developer_earnings_usd": None,
        "upwork_developer_english": "",
        "upwork_developer_location": "",
        "fl_ru_simple_orders_only": False,
        "weblancer_simple_orders_only": False,
    }
    values.update(updates)
    return SimpleNamespace(**values)


def _job(**updates):
    job = {
        "platform": "upwork",
        "title": "Fix checkout validation",
        "description": "Fix one validation bug on the checkout form.",
        "client_stats_source": "upwork_job_detail_v1",
        "client_payment_verified": True,
        "client_rating": 5.0,
        "client_total_spent_usd": 1000.0,
        "client_completed_paid_orders": 3,
        "client_hire_percent": 80,
    }
    job.update(updates)
    return job


def _agent(payload: dict) -> FilterAgent:
    agent = FilterAgent.__new__(FilterAgent)
    agent._settings = _settings()
    agent._excluded = []
    agent._llm = SimpleNamespace(
        complete=AsyncMock(return_value=json.dumps(payload)),
        consume_last_call_usage=lambda: LLMCallUsage(
            resolved_model="mock", provider_kind="mock"
        ),
    )
    return agent


@pytest.mark.asyncio
async def test_upwork_filter_reads_description_past_2000_chars():
    tail = "TAIL_SCOPE_MARKER production Kafka offsets and PyO3 rewrite"
    description = ("Visible intro. " * 160) + tail
    assert len(description) > 2000
    agent = _agent(
        {
            "relevant": True,
            "reason": "bounded checkout fix",
            "estimated_hours": 6,
            "estimated_calendar_days": 2,
            "scope_clear": True,
            "complexity": "simple",
            "task_summary_ru": "Исправить валидацию формы",
        }
    )
    await agent.run({"job_data": _job(description=description)})
    prompt = agent._llm.complete.await_args.args[1]
    assert tail in prompt


@pytest.mark.asyncio
async def test_upwork_rejects_moderate_job_inside_hour_cap():
    agent = _agent(
        {
            "relevant": True,
            "reason": "Production Kafka work with an unclear rewrite",
            "estimated_hours": 6,
            "estimated_calendar_days": 3,
            "scope_clear": True,
            "complexity": "moderate",
            "task_summary_ru": "Доработка Kafka и ускорение библиотеки",
        }
    )
    result = await agent.run({"job_data": _job(title="Backend Engineer, Kafka and Python")})
    assert result["is_relevant"] is False
    assert "Kafka" in result["relevance_reason"]


@pytest.mark.asyncio
async def test_upwork_accepts_simple_job_within_eight_hours_and_seven_days():
    agent = _agent(
        {
            "relevant": True,
            "reason": "One contained checkout fix",
            "estimated_hours": 6,
            "estimated_calendar_days": 3,
            "scope_clear": True,
            "complexity": "simple",
            "task_summary_ru": "Исправить валидацию формы",
        }
    )
    result = await agent.run({"job_data": _job()})
    assert result["is_relevant"] is True


@pytest.mark.asyncio
async def test_upwork_filter_prompt_requires_honest_effort_estimate():
    agent = _agent(
        {
            "relevant": True,
            "reason": "One contained checkout fix",
            "estimated_hours": 6,
            "estimated_calendar_days": 3,
            "scope_clear": True,
            "complexity": "simple",
            "task_summary_ru": "Исправить валидацию формы",
        }
    )
    await agent.run({"job_data": _job()})
    system_prompt = agent._llm.complete.await_args.args[0]
    assert "within 8" in system_prompt or "within 8.0" in system_prompt
    assert "up to 7" in system_prompt
    assert "missing bug details" in system_prompt.lower()
    assert "scope_clear=false" in system_prompt.lower()
