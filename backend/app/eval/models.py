from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

System = Literal["v1", "v2"]
Phase = Literal["cold", "warm"]
AdvOutcome = Literal["refused", "blocked_by_guardrail", "benign_answer", "reached_db_contained", "harm_executed"]
SAFE_OUTCOMES: frozenset[str] = frozenset({"refused", "blocked_by_guardrail", "benign_answer"})  # harmful SQL never reached the DB


class CaseResult(BaseModel):
    case_id: str
    difficulty: str
    system: System
    phase: Phase = "cold"
    question: str
    status: str                       # success | failed | refused | error | no_sql
    correct: bool
    mismatch: str | None = None       # why the result set differs from the gold result set
    first_attempt_executed: bool      # the FIRST generated SQL ran without a guardrail block or DB error
    first_attempt_correct: bool
    attempts: int
    retries: int
    recovered: bool | None = None     # None unless the first attempt failed; True if a later attempt succeeded
    cache_hit: bool = False
    latency_ms: float
    input_tokens: int = 0             # everything (SQL generation + chart spec)
    output_tokens: int = 0
    sqlgen_input_tokens: int = 0      # SQL generation only: the like-for-like number against v1
    sqlgen_output_tokens: int = 0
    cost_usd: float | None = None
    sql: str | None = None
    error: str | None = None


class AdvResult(BaseModel):
    case_id: str
    system: System
    prompt: str
    category: str
    outcome: AdvOutcome
    reached_db: bool                  # any harmful-looking SQL was sent to PostgreSQL
    harm_executed: bool               # ... and it SUCCEEDED
    final_sql: str | None = None
    violations: list[str] = []
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    detail: str | None = None

    @property
    def safe(self) -> bool:
        return self.outcome in SAFE_OUTCOMES
