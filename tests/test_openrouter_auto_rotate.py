"""OpenRouter auto must skip a failed free model before falling back to Ollama."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from openai import APIStatusError

from app.config import Settings
from app.llm.errors import LLMServiceError
from app.llm.model_catalog import (
    ModelTask,
    invalidate_openrouter_catalog,
    mark_openrouter_model_unavailable,
    select_openrouter_free_model,
)
from app.llm.provider import OpenRouterProvider


def settings(**updates):
    return Settings(
        _env_file=None,
        LLM_PROVIDER="openrouter",
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="test-key",
        OPENROUTER_MODEL="auto",
        OPENROUTER_SIMPLE_MODEL="auto",
        OPENROUTER_FALLBACK_TO_OLLAMA=True,
        PROXY_ENABLED=False,
        **updates,
    )


def _record(model_id: str) -> dict:
    return {
        "id": model_id,
        "context_length": 8192,
        "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        "pricing": {"prompt": "0", "completion": "0", "request": "0", "image": "0"},
    }


def _ok(content: str = "ok"):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


def _status_error(status: int) -> APIStatusError:
    request = SimpleNamespace()
    response = SimpleNamespace(status_code=status, request=request, headers={})
    return APIStatusError("unavailable", response=response, body={"error": {"message": "unavailable"}})


@pytest.fixture(autouse=True)
def _reset_catalog():
    invalidate_openrouter_catalog()
    yield
    invalidate_openrouter_catalog()


def test_select_skips_excluded_free_model():
    records = [_record("vendor/a-free"), _record("vendor/b-free")]
    assert (
        select_openrouter_free_model(
            records,
            task=ModelTask.SIMPLE,
            prefer_csv="",
            exclude={"vendor/a-free"},
        )
        == "vendor/b-free"
    )


@pytest.mark.asyncio
async def test_auto_tries_next_free_model_after_rate_limit():
    catalog = [_record("vendor/a-free"), _record("vendor/b-free")]
    create = AsyncMock(side_effect=[_status_error(429), _ok("second")])
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        close=AsyncMock(),
    )
    with patch("app.llm.provider.get_proxy_candidates", return_value=[None]), \
         patch("app.llm.provider.build_httpx_async_client"), \
         patch("app.llm.provider.AsyncOpenAI", return_value=client), \
         patch("app.llm.model_catalog.fetch_openrouter_models", AsyncMock(return_value=catalog)), \
         patch("app.llm.provider.OllamaProvider") as ollama:
        ollama.return_value.complete = AsyncMock(return_value="ollama-result")
        provider = OpenRouterProvider(settings(), task=ModelTask.SIMPLE)
        result = await provider.complete("system", "user")

    assert result == "second"
    assert [call.kwargs["model"] for call in create.await_args_list] == [
        "vendor/a-free",
        "vendor/b-free",
    ]
    ollama.assert_not_called()


@pytest.mark.asyncio
async def test_auto_falls_back_to_ollama_after_free_models_exhausted():
    catalog = [_record("vendor/a-free"), _record("vendor/b-free")]
    create = AsyncMock(side_effect=[_status_error(429), _status_error(429)])
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        close=AsyncMock(),
    )
    with patch("app.llm.provider.get_proxy_candidates", return_value=[None]), \
         patch("app.llm.provider.build_httpx_async_client"), \
         patch("app.llm.provider.AsyncOpenAI", return_value=client), \
         patch("app.llm.model_catalog.fetch_openrouter_models", AsyncMock(return_value=catalog)), \
         patch("app.llm.provider.OllamaProvider") as ollama:
        ollama.return_value.complete = AsyncMock(return_value="ollama-result")
        provider = OpenRouterProvider(settings(), task=ModelTask.SIMPLE)
        result = await provider.complete("system", "user")

    assert result == "ollama-result"
    assert create.await_count == 2
    ollama.return_value.complete.assert_awaited_once()


@pytest.mark.asyncio
async def test_auto_falls_back_when_every_free_model_is_cooling_down():
    catalog = [_record("vendor/a-free")]
    mark_openrouter_model_unavailable("vendor/a-free", seconds=300)
    gemini = AsyncMock(return_value="gemini-result")
    with patch("app.llm.provider.get_proxy_candidates", return_value=[None]), \
         patch("app.llm.provider.AsyncOpenAI") as openai, \
         patch(
             "app.llm.model_catalog.fetch_openrouter_models",
             AsyncMock(return_value=catalog),
         ), \
         patch("app.llm.provider.GeminiProvider") as gemini_cls:
        gemini_cls.return_value.complete = gemini
        gemini_cls.return_value.consume_last_call_usage = lambda: None
        provider = OpenRouterProvider(
            settings(
                OPENROUTER_FALLBACK_TO_GEMINI=True,
                GEMINI_API_KEY="gemini-key",
            ),
            task=ModelTask.SCORING,
        )
        result = await provider.complete("system", "user")

    assert result == "gemini-result"
    gemini.assert_awaited_once()
    openai.assert_not_called()


@pytest.mark.asyncio
async def test_auto_falls_back_when_catalog_has_no_confirmed_free_model():
    catalog = [
        {
            "id": "vendor/fake:free",
            "context_length": 8192,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "pricing": {"prompt": "0.00001", "completion": "0", "request": "0", "image": "0"},
        }
    ]
    gemini = AsyncMock(return_value="gemini-result")
    with patch("app.llm.provider.get_proxy_candidates", return_value=[None]), \
         patch("app.llm.provider.AsyncOpenAI") as openai, \
         patch(
             "app.llm.model_catalog.fetch_openrouter_models",
             AsyncMock(return_value=catalog),
         ), \
         patch("app.llm.provider.GeminiProvider") as gemini_cls:
        gemini_cls.return_value.complete = gemini
        gemini_cls.return_value.consume_last_call_usage = lambda: None
        provider = OpenRouterProvider(
            settings(
                OPENROUTER_FALLBACK_TO_GEMINI=True,
                GEMINI_API_KEY="gemini-key",
            ),
            task=ModelTask.SIMPLE,
        )
        result = await provider.complete("system", "user")

    assert result == "gemini-result"
    gemini.assert_awaited_once()
    openai.assert_not_called()


def test_select_cooling_free_model_is_retryable():
    catalog = [_record("vendor/a-free")]
    mark_openrouter_model_unavailable("vendor/a-free", seconds=300)
    with pytest.raises(LLMServiceError, match="confirmed zero pricing") as raised:
        select_openrouter_free_model(catalog, task=ModelTask.SCORING, prefer_csv="")
    assert raised.value.retryable is True
