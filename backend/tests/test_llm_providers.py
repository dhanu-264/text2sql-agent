from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.llm.base import LLMResponse
from app.llm.fake import FakeLLM
from app.llm.providers import AnthropicChat, GeminiChat, OpenAIChat, get_llm
from tests.agent_stubs import make_settings

MSGS = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}, {"role": "user", "content": "again"}]


def transport(reply: dict, seen: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(url=str(request.url), headers=dict(request.headers), body=json.loads(request.content))
        return httpx.Response(200, json=reply)
    return httpx.MockTransport(handler)


async def test_openai_request_and_parse() -> None:
    seen: dict = {}
    reply = {"choices": [{"message": {"content": "SELECT 1"}}], "usage": {"prompt_tokens": 11, "completion_tokens": 3}}
    out = await OpenAIChat("sk", "gpt-x", transport=transport(reply, seen)).complete("SYS", MSGS, max_tokens=99, temperature=0.2, json_mode=True)
    assert seen["url"] == "https://api.openai.com/v1/chat/completions" and seen["headers"]["authorization"] == "Bearer sk"
    body = seen["body"]
    assert body["model"] == "gpt-x" and body["max_completion_tokens"] == 99 and body["temperature"] == 0.2
    assert body["messages"][0] == {"role": "system", "content": "SYS"} and body["messages"][1:] == MSGS
    assert body["response_format"] == {"type": "json_object"}
    assert out == LLMResponse("SELECT 1", 11, 3, "gpt-x", out.latency_ms)


async def test_gemini_request_and_parse_counts_thinking_tokens() -> None:
    seen: dict = {}
    reply = {"candidates": [{"content": {"parts": [{"text": "SEL"}, {"text": "ECT 1"}]}}],
             "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 4, "thoughtsTokenCount": 10}}
    out = await GeminiChat("gk", "gem", transport=transport(reply, seen)).complete("SYS", MSGS, json_mode=True)
    assert seen["url"].endswith("/models/gem:generateContent") and seen["headers"]["x-goog-api-key"] == "gk"
    body = seen["body"]
    assert body["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]  # assistant -> model
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert (out.text, out.input_tokens, out.output_tokens) == ("SELECT 1", 7, 14)


async def test_anthropic_request_and_parse() -> None:
    seen: dict = {}
    reply = {"content": [{"type": "text", "text": "SELECT 1"}, {"type": "tool_use"}], "usage": {"input_tokens": 5, "output_tokens": 2}}
    out = await AnthropicChat("ak", "claude-x", transport=transport(reply, seen)).complete("SYS", MSGS, max_tokens=50)
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "ak" and seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["body"]["system"] == "SYS" and seen["body"]["messages"] == MSGS and seen["body"]["max_tokens"] == 50
    assert (out.text, out.input_tokens, out.output_tokens) == ("SELECT 1", 5, 2)


async def test_http_errors_propagate_after_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(_: float) -> None: ...
    monkeypatch.setattr("app.core.http.asyncio.sleep", no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(529)

    with pytest.raises(httpx.HTTPStatusError):
        await AnthropicChat("k", "m", transport=httpx.MockTransport(handler)).complete("s", MSGS)
    assert calls["n"] == 4


def test_factory_defaults_and_missing_keys() -> None:
    assert get_llm(make_settings(llm_provider="openai", openai_api_key=SecretStr("k"))).model == "gpt-4o-mini"
    assert get_llm(make_settings(llm_provider="gemini", gemini_api_key=SecretStr("k"))).model == "gemini-2.5-flash"
    llm = get_llm(make_settings(llm_provider="anthropic", anthropic_api_key=SecretStr("k"), llm_model="custom"))
    assert isinstance(llm, AnthropicChat) and llm.model == "custom"
    for provider in ("openai", "gemini", "anthropic"):
        with pytest.raises(ValueError, match=f"{provider.upper()}_API_KEY"):
            get_llm(make_settings(llm_provider=provider))


async def test_fake_llm_script_and_exhaustion() -> None:
    llm = FakeLLM(["a"])
    assert (await llm.complete("s", MSGS)).text == "a"
    with pytest.raises(AssertionError, match="exhausted"):
        await llm.complete("s", MSGS)
    assert llm.calls[0].messages == MSGS


def test_simulated_provider_needs_no_key_and_applies_latency() -> None:
    from app.eval.simulated_llm import SimulatedLLM
    llm = get_llm(make_settings(llm_provider="simulated", sim_latency_ms=125))
    assert isinstance(llm, SimulatedLLM) and llm.profile.latency_s == 0.125
