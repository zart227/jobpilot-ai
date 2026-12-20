import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import APIStatusError

from app.config import Settings
from app.llm.model_catalog import ModelTask
from app.llm.provider import (
    OpenRouterProvider,
    SambaNovaProvider,
    get_llm_provider,
    get_scoring_llm_provider,
    get_simple_llm_provider,
)
from app.services.pipeline_llm_ledger import stage_entry


def config(**updates):
    return Settings(_env_file=None, **{
        "LLM_PROVIDER": "openai",
        "LLM_SIMPLE_PROVIDER": "sambanova",
        "OPENAI_API_KEY": "openai-test",
        "SAMBANOVA_API_KEY": "sambanova-test",
        "SAMBANOVA_MODEL": "gpt-oss-120b",
        "SAMBANOVA_SIMPLE_MODEL": "gemma-4-31B-it",
        "PROXY_ENABLED": False,
        **updates,
    })


def test_sambanova_settings_and_routing():
    cfg = config()
    assert cfg.sambanova_api_key == "sambanova-test"
    simple = get_simple_llm_provider(cfg)
    scoring = get_scoring_llm_provider(cfg)
    main = get_llm_provider(config(LLM_PROVIDER="sambanova"))
    assert isinstance(simple, SambaNovaProvider)
    assert simple._model == "gemma-4-31B-it"
    assert isinstance(scoring, SambaNovaProvider)
    assert scoring._model == "gpt-oss-120b"
    assert isinstance(main, SambaNovaProvider)
    assert main._model == "gpt-oss-120b"
    assert stage_entry("filter", "simple", cfg)["provider"] == "sambanova:gemma-4-31B-it"
    assert stage_entry("score", "scoring", cfg)["provider"] == "sambanova:gpt-oss-120b"


def test_missing_sambanova_key():
    with pytest.raises(ValueError, match="SAMBANOVA_API_KEY"):
        SambaNovaProvider(config(SAMBANOVA_API_KEY=""))


@pytest.mark.asyncio
async def test_sambanova_complete_uses_openai_compat_endpoint():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "gemma-4-31B-it",
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "ok"},
            }],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client):
        provider = SambaNovaProvider(config(), model="gemma-4-31B-it")
        assert await provider.complete("system", "user", temperature=0.2) == "ok"
    assert client.is_closed
    assert len(seen) == 1
    assert str(seen[0].url) == "https://api.sambanova.ai/v1/chat/completions"
    payload = json.loads(seen[0].content)
    assert payload["model"] == "gemma-4-31B-it"
    usage = provider.consume_last_call_usage()
    assert usage is not None
    assert usage.provider_kind == "sambanova"
    assert usage.resolved_model == "gemma-4-31B-it"


@pytest.mark.asyncio
async def test_openrouter_falls_back_to_sambanova_when_earlier_providers_unavailable():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        OPENROUTER_SIMPLE_MODEL="small:free",
        GEMINI_API_KEY="",
        GROQ_API_KEY="",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
        OPENROUTER_FALLBACK_TO_GROQ=True,
        OPENROUTER_FALLBACK_TO_SAMBANOVA=True,
    )
    openrouter_client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    sambanova = AsyncMock(return_value="sambanova-result")
    with patch("app.llm.provider.build_httpx_async_client", return_value=openrouter_client), \
         patch("app.llm.provider.SambaNovaProvider") as sambanova_cls, \
         patch("app.llm.provider.GeminiProvider") as gemini_cls, \
         patch("app.llm.provider.GroqProvider") as groq_cls, \
         patch("app.llm.provider.OllamaProvider") as ollama:
        sambanova_cls.return_value.complete = sambanova
        provider = OpenRouterProvider(cfg, model="small:free", task=ModelTask.SIMPLE)
        assert await provider.complete("system", "user") == "sambanova-result"
        sambanova.assert_awaited_once()
        gemini_cls.assert_not_called()
        groq_cls.assert_not_called()
        ollama.assert_not_called()


@pytest.mark.asyncio
async def test_openrouter_does_not_use_sambanova_without_key():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        SAMBANOVA_API_KEY="",
        GEMINI_API_KEY="",
        GROQ_API_KEY="",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
        OPENROUTER_FALLBACK_TO_GROQ=True,
        OPENROUTER_FALLBACK_TO_SAMBANOVA=True,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client), \
         patch("app.llm.provider.SambaNovaProvider") as sambanova_cls:
        provider = OpenRouterProvider(cfg, model="small:free")
        with pytest.raises(APIStatusError):
            await provider.complete("system", "user")
        sambanova_cls.assert_not_called()
