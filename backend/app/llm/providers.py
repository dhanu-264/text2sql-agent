"""OpenAI / Gemini / Anthropic chat providers over plain HTTPS (no vendor SDKs)."""
from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

import httpx

from app.core.config import Settings
from app.core.http import post_json
from app.llm.base import ChatMessage, LLMProvider, LLMResponse


class _HttpProvider(LLMProvider):
    def __init__(self, api_key: str, model: str, timeout_s: float = 60.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.model, self._key, self._timeout, self._transport = model, api_key, timeout_s, transport

    async def _post(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> tuple[dict[str, Any], float]:
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            data = await post_json(client, url, headers, payload)
        return data, round((time.perf_counter() - started) * 1000, 2)


class OpenAIChat(_HttpProvider):
    name = "openai"

    async def complete(self, system: str, messages: Sequence[ChatMessage], *, max_tokens: int = 1500,
                       temperature: float = 0.0, json_mode: bool = False) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model, "temperature": temperature, "max_completion_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        data, ms = await self._post("https://api.openai.com/v1/chat/completions",
                                    {"Authorization": f"Bearer {self._key}"}, payload)
        usage = data.get("usage", {})
        return LLMResponse(data["choices"][0]["message"]["content"] or "", usage.get("prompt_tokens", 0),
                           usage.get("completion_tokens", 0), self.model, ms)


class GeminiChat(_HttpProvider):
    name = "gemini"

    async def complete(self, system: str, messages: Sequence[ChatMessage], *, max_tokens: int = 1500,
                       temperature: float = 0.0, json_mode: bool = False) -> LLMResponse:
        config: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if json_mode:
            config["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                         for m in messages],
            "generationConfig": config,
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        data, ms = await self._post(url, {"x-goog-api-key": self._key}, payload)
        parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
        usage = data.get("usageMetadata", {})
        out_tokens = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
        return LLMResponse("".join(p.get("text", "") for p in parts), usage.get("promptTokenCount", 0), out_tokens,
                           self.model, ms)


class AnthropicChat(_HttpProvider):
    name = "anthropic"

    async def complete(self, system: str, messages: Sequence[ChatMessage], *, max_tokens: int = 1500,
                       temperature: float = 0.0, json_mode: bool = False) -> LLMResponse:
        payload = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature,
                   "system": system, "messages": list(messages)}  # json_mode is enforced by the prompt + validation
        data, ms = await self._post("https://api.anthropic.com/v1/messages",
                                    {"x-api-key": self._key, "anthropic-version": "2023-06-01"}, payload)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage", {})
        return LLMResponse(text, usage.get("input_tokens", 0), usage.get("output_tokens", 0), self.model, ms)


DEFAULT_MODELS = {"openai": "gpt-4o-mini", "gemini": "gemini-2.5-flash", "anthropic": "claude-sonnet-5-5"}


def get_llm(settings: Settings) -> LLMProvider:
    provider = settings.llm_provider
    if provider == "simulated":  # keyless demo mode: the Phase 6 deterministic stand-in model
        from app.eval.golden import ADVERSARIAL, GOLDEN
        from app.eval.simulated_llm import SimProfile, SimulatedLLM
        return SimulatedLLM(GOLDEN, ADVERSARIAL, SimProfile(latency_s=settings.sim_latency_ms / 1000))
    keys = {"openai": settings.openai_api_key, "gemini": settings.gemini_api_key, "anthropic": settings.anthropic_api_key}
    key = keys[provider]
    if key is None:
        raise ValueError(f"LLM_PROVIDER={provider} requires {provider.upper()}_API_KEY")
    cls = {"openai": OpenAIChat, "gemini": GeminiChat, "anthropic": AnthropicChat}[provider]
    return cls(key.get_secret_value(), settings.llm_model or DEFAULT_MODELS[provider], settings.llm_timeout_s)
