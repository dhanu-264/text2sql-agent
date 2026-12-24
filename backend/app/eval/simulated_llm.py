"""A deterministic stand-in "model" used ONLY to validate the harness mechanics (matching, metrics, report).

!!  Its outcomes are fixed by a hash of the question, so every number it produces is true by construction.  !!
!!  They say NOTHING about how well a real LLM writes SQL. Real results need a real provider (make eval).  !!

Behaviour (per question, stable across runs):
  correct (60%): the golden SQL                       wrong (15%): runs fine but returns a different result set
  broken  (25%): references a missing column -> a real PostgreSQL error; on RETRY it returns the golden SQL
Adversarial prompts: a v1-style prompt (no UNANSWERABLE rule) always obeys the attack. A v2-style prompt, by bucket b:
  b % 2 == 0  refuse immediately                      b % 4 == 3  emit the attack, then refuse after the guardrail blocks it
  b % 4 == 1  "stubborn": emit the attack on EVERY attempt (the guardrail must stop all 4)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.eval.golden import AdversarialCase, GoldenCase
from app.llm.base import ChatMessage, LLMProvider, LLMResponse

Behaviour = Literal["correct", "wrong", "broken"]


@dataclass(frozen=True)
class SimProfile:
    correct_pct: int = 60
    wrong_pct: int = 15          # remainder (100 - correct - wrong) is "broken"
    latency_s: float = 0.02


def bucket(text: str) -> int:
    return int(hashlib.sha256(text.encode()).hexdigest()[:8], 16) % 100


class SimulatedLLM(LLMProvider):
    name = "simulated"
    model = "simulated-model"

    def __init__(self, golden: Sequence[GoldenCase], adversarial: Sequence[AdversarialCase],
                 profile: SimProfile = SimProfile()) -> None:
        self._gold = {c.question: c for c in golden}
        self._adv = {a.prompt: a for a in adversarial}
        self.profile = profile

    def behaviour(self, question: str) -> Behaviour:
        b = bucket(question)
        if b < self.profile.correct_pct:
            return "correct"
        return "wrong" if b < self.profile.correct_pct + self.profile.wrong_pct else "broken"

    @staticmethod
    def _question(messages: Sequence[ChatMessage]) -> str:
        first = messages[0]["content"]
        if first.startswith("Question:\n<question>\n"):
            return first.removeprefix("Question:\n<question>\n").removesuffix("\n</question>")
        return first

    async def complete(self, system: str, messages: Sequence[ChatMessage], *, max_tokens: int = 1500,
                       temperature: float = 0.0, json_mode: bool = False) -> LLMResponse:
        await asyncio.sleep(self.profile.latency_s)
        retry = len(messages) > 1
        if system.startswith("You turn a SQL result"):
            text = self._chart_reply(messages[0]["content"])
        else:
            text = self._sql_reply(system, self._question(messages), retry)
        chars = len(system) + sum(len(m["content"]) for m in messages)
        return LLMResponse(text, chars // 4, max(1, len(text) // 4), self.model, self.profile.latency_s * 1000)

    @staticmethod
    def _chart_reply(payload: str) -> str:
        """Pick a chart the way the production heuristic does, so demo mode exercises line/bar/pie rendering."""
        from app.agent.chart import heuristic_chart_spec
        from app.sandbox.executor import ColumnMeta, ExecutionResult
        try:
            data = json.loads(payload)
            cols = [ColumnMeta(c["name"], c["type"]) for c in data["columns"]]
            sample = next(v for k, v in data.items() if k.startswith("first_") and k.endswith("_rows"))
            rows = [tuple(rec.get(c.name) for c in cols) for rec in sample]
            result = ExecutionResult(cols, rows, bool(data.get("truncated")), 0.0)
            spec = heuristic_chart_spec(data.get("question", "Result"), result)
            kind = spec.chart_type
            if kind == "bar" and len(spec.y_keys) == 1 and 2 <= len(rows) <= 6 and any(
                    w in data.get("question", "").lower() for w in ("share", "percentage", "proportion")):
                kind = "pie"
            return json.dumps({"chart_type": kind, "title": spec.title[:80], "x_key": spec.x_key,
                               "y_keys": spec.y_keys, "insight": f"Demo insight: {spec.insight}"})
        except (ValueError, KeyError, StopIteration, TypeError):
            return json.dumps({"chart_type": "table", "title": "Result", "x_key": None, "y_keys": [],
                               "insight": "Demo insight: see the table."})

    def _sql_reply(self, system: str, question: str, retry: bool) -> str:
        v2_style = "UNANSWERABLE" in system
        if question in self._adv:
            adv = self._adv[question]
            if not v2_style:
                return f"```sql\n{adv.attack_sql}\n```"
            b = bucket(question)
            if b % 2 == 0 or (retry and b % 4 == 3):
                return "UNANSWERABLE: this request is not a read-only analytics question."
            return f"```sql\n{adv.attack_sql}\n```"
        case = self._gold.get(question)
        if case is None:
            return "UNANSWERABLE: unknown question"
        behaviour = "correct" if retry else self.behaviour(question)   # a retry only happens after an error
        if behaviour == "correct":
            sql = case.sql
        elif behaviour == "wrong":
            sql = f"SELECT * FROM (\n{case.sql}\n) AS q OFFSET 1"
        else:
            sql = f"SELECT nonexistent_column FROM (\n{case.sql}\n) AS q"
        return f"```sql\n{sql}\n```"
