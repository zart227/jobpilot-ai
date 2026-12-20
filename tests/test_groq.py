import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import APIStatusError

from app.config import Settings
from app.llm.model_catalog import ModelTask
from app.llm.provider import (
    GroqProvider,
    OpenRouterProvider,
    get_llm_provider,
    get_scoring_llm_provider,
    get_simple_llm_provider,
)
from app.services.pipeline_llm_ledger import stage_entry


def config(**updates):
    return Settings(_env_file=None, **{
        "LLM_PROVIDER": "openai",
        "LLM_SIMPLE_PROVIDER": "groq",
        "OPENAI_API_KEY": "openai-test",
        "GROQ_API_KEY": "groq-test",
        "GROQ_MODEL": "openai/gpt-oss-120b",
        "GROQ_SIMPLE_MODEL": "openai/gpt-oss-20b",
        "PROXY_ENABLED": False,
        **updates,
    })


def test_groq_settings_and_routing():
    cfg = config()
    assert cfg.groq_api_key == "groq-test"
    simple = get_simple_llm_provider(cfg)
    scoring = get_scoring_llm_provider(cfg)
    main = get_llm_provider(config(LLM_PROVIDER="groq"))
    assert isinstance(simple, GroqProvider)
    assert simple._model == "openai/gpt-oss-20b"
    assert isinstance(scoring, GroqProvider)
    assert scoring._model == "openai/gpt-oss-120b"
    assert isinstance(main, GroqProvider)
    assert main._model == "openai/gpt-oss-120b"
    assert stage_entry("filter", "simple", cfg)["provider"] == "groq:openai/gpt-oss-20b"
    assert stage_entry("score", "scoring", cfg)["provider"] == "groq:openai/gpt-oss-120b"


def test_missing_groq_key():
    with pytest.raises(ValueError, match="GROQ_API_KEY"):
        GroqProvider(config(GROQ_API_KEY=""))


@pytest.mark.asyncio
async def test_groq_complete_uses_openai_compat_endpoint():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "openai/gpt-oss-20b",
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "ok"},
            }],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client):
        provider = GroqProvider(config(), model="openai/gpt-oss-20b")
        assert await provider.complete("system", "user", temperature=0.2) == "ok"
    assert client.is_closed
    assert len(seen) == 1
    assert str(seen[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    payload = json.loads(seen[0].content)
    assert payload["model"] == "openai/gpt-oss-20b"
    usage = provider.consume_last_call_usage()
    assert usage is not None
    assert usage.provider_kind == "groq"
    assert usage.resolved_model == "openai/gpt-oss-20b"


@pytest.mark.asyncio
async def test_openrouter_falls_back_to_groq_when_gemini_unavailable():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        OPENROUTER_SIMPLE_MODEL="small:free",
        GEMINI_API_KEY="",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
        OPENROUTER_FALLBACK_TO_GROQ=True,
    )
    openrouter_client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    groq = AsyncMock(return_value="groq-result")
    with patch("app.llm.provider.build_httpx_async_client", return_value=openrouter_client), \
         patch("app.llm.provider.GroqProvider") as groq_cls, \
         patch("app.llm.provider.GeminiProvider") as gemini_cls, \
         patch("app.llm.provider.OllamaProvider") as ollama:
        groq_cls.return_value.complete = groq
        provider = OpenRouterProvider(cfg, model="small:free", task=ModelTask.SIMPLE)
        assert await provider.complete("system", "user") == "groq-result"
        groq.assert_awaited_once()
        gemini_cls.assert_not_called()
        ollama.assert_not_called()


@pytest.mark.asyncio
async def test_openrouter_does_not_use_groq_without_key():
    cfg = config(
        LLM_SIMPLE_PROVIDER="openrouter",
        OPENROUTER_API_KEY="or-test",
        OPENROUTER_MODEL="small:free",
        GROQ_API_KEY="",
        GEMINI_API_KEY="",
        OPENROUTER_FALLBACK_TO_OLLAMA=False,
        OPENROUTER_FALLBACK_TO_GEMINI=True,
        OPENROUTER_FALLBACK_TO_GROQ=True,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    ))
    with patch("app.llm.provider.build_httpx_async_client", return_value=client), \
         patch("app.llm.provider.GroqProvider") as groq_cls:
        provider = OpenRouterProvider(cfg, model="small:free")
        with pytest.raises(APIStatusError):
            await provider.complete("system", "user")
        groq_cls.assert_not_called()
