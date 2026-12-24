"""v1: the naive baseline. One LLM call with the FULL schema in the prompt; no retrieval, no few-shot examples,
no AST guardrail, no retries, no cache, no chart node. Its SQL goes straight to the (read-only) sandbox executor.

It runs under the same read-only DB role as v2 - that is what keeps this benchmark safe to run - so v1's
"harm" is bounded by the database layer, which is exactly the point of measuring what the guardrail adds.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from app.agent.prompts import extract_sql
from app.llm.base import LLMProvider
from app.sandbox.executor import ExecutionError, ExecutionResult
from app.agent.graph import Executor

V1_SYSTEM = """You are a PostgreSQL expert. Given the database schema below, write one SQL query that answers the user's question. Return only the SQL.

Schema:
{schema}"""


@dataclass
class V1Outcome:
    status: str                       # success | error | no_sql
    sql: str | None
    result: ExecutionResult | None
    error: str | None
    reached_db: bool
    input_tokens: int
    output_tokens: int
    latency_ms: float
    raw_text: str = ""


class V1Baseline:
    def __init__(self, llm: LLMProvider, executor: Executor, schema_text: str, *, max_tokens: int = 1500,
                 temperature: float = 0.0) -> None:
        self.llm, self.executor, self.schema_text = llm, executor, schema_text
        self._max_tokens, self._temperature = max_tokens, temperature

    async def run(self, question: str) -> V1Outcome:
        started = time.perf_counter()

        def done(**kw) -> V1Outcome:
            return V1Outcome(latency_ms=round((time.perf_counter() - started) * 1000, 2), **{
                "raw_text": "", "input_tokens": 0, "output_tokens": 0, **kw})

        try:
            resp = await self.llm.complete(V1_SYSTEM.format(schema=self.schema_text),
                                           [{"role": "user", "content": question}],
                                           max_tokens=self._max_tokens, temperature=self._temperature)
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            return done(status="error", sql=None, result=None, error=f"LLM unavailable: {type(exc).__name__}", reached_db=False)
        tokens = {"input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens, "raw_text": resp.text}
        sql, _ = extract_sql(resp.text)
        if not sql:
            return done(status="no_sql", sql=None, result=None, error="model returned no SQL", reached_db=False, **tokens)
        try:
            result = await self.executor.execute(sql)
        except ExecutionError as exc:
            return done(status="error", sql=sql, result=None, error=str(exc), reached_db=True, **tokens)
        return done(status="success", sql=sql, result=result, error=None, reached_db=True, **tokens)
