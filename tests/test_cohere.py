import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import APIStatusError

from app.config import Settings
from app.llm.model_catalog import ModelTask
from app.llm.provider import (
    CohereProvider,
    OpenRouterProvider,
    get_llm_provider,
    get_scoring_llm_provider,
    get_simple_llm_provider,
)
from app.services.pipeline_llm_ledger import stage_entry


def config(**updates):
    return Settings(_env_file=None, **{
        "LLM_PROVIDER": "openai",
        "LLM_SIMPLE_PROVIDER": "cohere",
        "OPENAI_API_KEY": "openai-test",
        "COHERE_API_KEY": "cohere-test",
        "COHERE_MODEL": "command-a-plus-05-2026",
        "COHERE_SIMPLE_MODEL": "command-r7b-12-2024",
        "PROXY_ENABLED": False,
        **updates,
    })


def test_cohere_settings_and_routing():
    cfg = config()
    assert cfg.cohere_api_key == "cohere-test"
    simple = get_simple_llm_provider(cfg)
    scoring = get_scoring_llm_provider(cfg)
    main = get_llm_provider(config(LLM_PROVIDER="cohere"))
    assert isinstance(simple, CohereProvider)
    assert simple._model == "command-r7b-12-2024"
    assert isinstance(scoring, CohereProvider)
    assert scoring._model == "command-a-plus-05-2026"
    assert isinstance(main, CohereProvider)
    assert main._model == "command-a-plus-05-2026"
    assert stage_entry("filter", "simple", cfg)["provider"] == "cohere:command-r7b-12-2024"
    assert stage_entry("score", "scoring", cfg)["provider"] == "cohere:command-a-plus-05-2026"


def test_missing_cohere_key():
    with pytest.raises(ValueError, match="COHERE_API_KEY"):
        CohereProvider(config(COHERE_API_KEY=""))


@pytest.mark.asyncio
async def test_cohere_complete_uses_openai_compat_endpoint():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "command-r7b-12-2024",
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "ok"},
            }],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client):
        provider = CohereProvider(config(), model="command-r7b-12-2024")
        assert await provider.complete("system", "user", temperature=0.2) == "ok"
    assert client.is_closed
    assert len(seen) == 1
    assert str(seen[0].url) == "https://api.cohere.ai/compatibility/v1/chat/completions"
    payload = json.loads(seen[0].content)
    assert payload["model"] == "command-r7b-12-2024"
    usage = provider.consume_last_call_usage()
    assert usage is not None
    assert usage.provider_kind == "cohere"
    assert usage.resolved_model == "command-r7b-12-2024"


@pytest.mark.asyncio
async def test_openrouter_falls_back_to_cohere_when_earlier_providers_unavailable():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        OPENROUTER_SIMPLE_MODEL="small:free",
        GEMINI_API_KEY="",
        GROQ_API_KEY="",
        SAMBANOVA_API_KEY="",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
        OPENROUTER_FALLBACK_TO_GROQ=True,
        OPENROUTER_FALLBACK_TO_SAMBANOVA=True,
        OPENROUTER_FALLBACK_TO_COHERE=True,
    )
    openrouter_client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    cohere = AsyncMock(return_value="cohere-result")
    with patch("app.llm.provider.build_httpx_async_client", return_value=openrouter_client), \
         patch("app.llm.provider.CohereProvider") as cohere_cls, \
         patch("app.llm.provider.GeminiProvider") as gemini_cls, \
         patch("app.llm.provider.GroqProvider") as groq_cls, \
         patch("app.llm.provider.SambaNovaProvider") as sambanova_cls, \
         patch("app.llm.provider.OllamaProvider") as ollama:
        cohere_cls.return_value.complete = cohere
        provider = OpenRouterProvider(cfg, model="small:free", task=ModelTask.SIMPLE)
        assert await provider.complete("system", "user") == "cohere-result"
        cohere.assert_awaited_once()
        gemini_cls.assert_not_called()
        groq_cls.assert_not_called()
        sambanova_cls.assert_not_called()
        ollama.assert_not_called()


@pytest.mark.asyncio
async def test_openrouter_does_not_use_cohere_without_key():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        COHERE_API_KEY="",
        GEMINI_API_KEY="",
        GROQ_API_KEY="",
        SAMBANOVA_API_KEY="",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
        OPENROUTER_FALLBACK_TO_GROQ=True,
        OPENROUTER_FALLBACK_TO_SAMBANOVA=True,
        OPENROUTER_FALLBACK_TO_COHERE=True,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client), \
         patch("app.llm.provider.CohereProvider") as cohere_cls:
        provider = OpenRouterProvider(cfg, model="small:free")
        with pytest.raises(APIStatusError):
            await provider.complete("system", "user")
        cohere_cls.assert_not_called()
