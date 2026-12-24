"""Guardrail + executor as a single call: what the LangGraph validation/execution nodes will use (Phase 4)."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Literal

from psycopg_pool import AsyncConnectionPool

from app.core.config import Settings
from app.sandbox.executor import ExecutionError, ExecutionResult, SandboxExecutor
from app.sandbox.guardrail import GuardrailResult, SqlGuardrail

log = logging.getLogger("sandbox")
Stage = Literal["guardrail", "execution", "ok"]


@dataclass
class SandboxOutcome:
    stage: Stage                       # where it stopped: guardrail (blocked) / execution (db error) / ok
    guardrail: GuardrailResult
    result: ExecutionResult | None = None
    error: ExecutionError | None = None
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.stage == "ok"

    @property
    def blocked(self) -> bool:
        return self.stage == "guardrail"

    @property
    def executed_sql(self) -> str | None:
        return self.guardrail.sql

    def error_for_llm(self) -> str | None:
        """Exact error text for the self-correction prompt (None when ok)."""
        if self.stage == "guardrail":
            return self.guardrail.error_message()
        if self.stage == "execution" and self.error:
            return f"PostgreSQL error: {self.error.message}"
        return None


class SandboxRunner:
    def __init__(self, pool: AsyncConnectionPool, settings: Settings) -> None:
        self.guardrail = SqlGuardrail(max_rows=settings.sandbox_max_rows)
        self.executor = SandboxExecutor(pool, timeout_ms=settings.sandbox_statement_timeout_ms,
                                        max_rows=settings.sandbox_max_rows)

    async def run(self, sql: str) -> SandboxOutcome:
        started = time.perf_counter()
        verdict = self.guardrail.validate(sql)
        if not verdict.allowed or verdict.sql is None:
            outcome = SandboxOutcome("guardrail", verdict, elapsed_ms=round((time.perf_counter() - started) * 1000, 2))
        else:
            try:
                result = await self.executor.execute(verdict.sql)
                outcome = SandboxOutcome("ok", verdict, result=result)
            except ExecutionError as exc:
                outcome = SandboxOutcome("execution", verdict, error=exc)
            outcome.elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        log.info("sandbox run", extra={"ctx": {
            "stage": outcome.stage, "ms": outcome.elapsed_ms, "sql": (verdict.sql or sql)[:300],
            "rows": outcome.result.row_count if outcome.result else None,
            "violations": [str(c) for c in sorted(verdict.codes)] or None,
            "error_kind": outcome.error.kind if outcome.error else None,
            "limit_applied": verdict.limit_applied,
        }})
        return outcome
