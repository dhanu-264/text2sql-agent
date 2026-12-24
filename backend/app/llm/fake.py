"""Scripted LLM for tests, demos and CI (deterministic, offline)."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.llm.base import ChatMessage, LLMProvider, LLMResponse

Reply = str | Callable[[str, Sequence[ChatMessage]], str]


@dataclass
class RecordedCall:
    system: str
    messages: list[ChatMessage]
    json_mode: bool


class FakeLLM(LLMProvider):
    """Returns `script` replies in order; the last reply repeats if `repeat_last` is set."""

    name = "fake"
    model = "fake-1"

    def __init__(self, script: Sequence[Reply], *, repeat_last: bool = False) -> None:
        self._script, self._repeat_last, self._i = list(script), repeat_last, 0
        self.calls: list[RecordedCall] = []

    async def complete(self, system: str, messages: Sequence[ChatMessage], *, max_tokens: int = 1500,
                       temperature: float = 0.0, json_mode: bool = False) -> LLMResponse:
        self.calls.append(RecordedCall(system, list(messages), json_mode))
        if self._i >= len(self._script):
            if not (self._repeat_last and self._script):
                raise AssertionError(f"FakeLLM script exhausted after {len(self._script)} replies")
            reply = self._script[-1]
        else:
            reply = self._script[self._i]
            self._i += 1
        text = reply(system, messages) if callable(reply) else reply
        in_chars = len(system) + sum(len(m["content"]) for m in messages)
        return LLMResponse(text, in_chars // 4, max(1, len(text) // 4), self.model, 1.0)
