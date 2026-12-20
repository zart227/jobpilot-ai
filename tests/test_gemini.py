import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import APIStatusError

from app.config import Settings
from app.llm.model_catalog import ModelTask
from app.llm.provider import (
    GeminiProvider,
    OpenRouterProvider,
    get_llm_provider,
    get_scoring_llm_provider,
    get_simple_llm_provider,
)
from app.services.pipeline_llm_ledger import stage_entry


def config(**updates):
    return Settings(_env_file=None, **{
        "LLM_PROVIDER": "openai",
        "LLM_SIMPLE_PROVIDER": "gemini",
        "OPENAI_API_KEY": "openai-test",
        "GEMINI_API_KEY": "gemini-test",
        "GEMINI_MODEL": "gemini-3.8-flash",
        "GEMINI_SIMPLE_MODEL": "gemini-3.5-flash-lite",
        "PROXY_ENABLED": False,
        **updates,
    })


def test_gemini_settings_and_routing():
    cfg = config()
    assert cfg.gemini_api_key == "gemini-test"
    simple = get_simple_llm_provider(cfg)
    scoring = get_scoring_llm_provider(cfg)
    main = get_llm_provider(config(LLM_PROVIDER="gemini"))
    assert isinstance(simple, GeminiProvider)
    assert simple._model == "gemini-3.5-flash-lite"
    assert isinstance(scoring, GeminiProvider)
    assert scoring._model == "gemini-3.8-flash"
    assert isinstance(main, GeminiProvider)
    assert main._model == "gemini-3.8-flash"
    assert stage_entry("filter", "simple", cfg)["provider"] == "gemini:gemini-3.5-flash-lite"
    assert stage_entry("score", "scoring", cfg)["provider"] == "gemini:gemini-3.8-flash"


def test_missing_gemini_key():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiProvider(config(GEMINI_API_KEY=""))


@pytest.mark.asyncio
async def test_gemini_complete_uses_openai_compat_endpoint():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "gemini-3.5-flash-lite",
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "ok"},
            }],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client):
        provider = GeminiProvider(config(), model="gemini-3.5-flash-lite")
        assert await provider.complete("system", "user", temperature=0.2) == "ok"
    assert client.is_closed
    assert len(seen) == 1
    assert str(seen[0].url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    payload = json.loads(seen[0].content)
    assert payload["model"] == "gemini-3.5-flash-lite"
    assert payload["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "user"},
    ]
    usage = provider.consume_last_call_usage()
    assert usage is not None
    assert usage.provider_kind == "gemini"
    assert usage.resolved_model == "gemini-3.5-flash-lite"


@pytest.mark.asyncio
async def test_openrouter_falls_back_to_gemini_after_rate_limit():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        OPENROUTER_SIMPLE_MODEL="small:free",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
    )
    openrouter_client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    gemini = AsyncMock(return_value="gemini-result")
    with patch("app.llm.provider.build_httpx_async_client", return_value=openrouter_client), \
         patch("app.llm.provider.GeminiProvider") as gemini_cls, \
         patch("app.llm.provider.OllamaProvider") as ollama:
        gemini_cls.return_value.complete = gemini
        provider = OpenRouterProvider(cfg, model="small:free", task=ModelTask.SIMPLE)
        assert await provider.complete("system", "user") == "gemini-result"
        gemini.assert_awaited_once()
        ollama.assert_not_called()


@pytest.mark.asyncio
async def test_openrouter_does_not_use_gemini_without_key():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        GEMINI_API_KEY="",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client), \
         patch("app.llm.provider.GeminiProvider") as gemini_cls:
        provider = OpenRouterProvider(cfg, model="small:free")
        with pytest.raises(APIStatusError):
            await provider.complete("system", "user")
        gemini_cls.assert_not_called()
