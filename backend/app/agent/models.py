"""Pydantic contracts shared by the agent graph, the SSE API (Phase 5) and the UI (Phase 7)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

NUMERIC_TYPES = frozenset({"int2", "int4", "int8", "float4", "float8", "numeric"})
TEMPORAL_TYPES = frozenset({"date", "timestamp", "timestamptz"})


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(input_tokens=self.input_tokens + other.input_tokens,
                          output_tokens=self.output_tokens + other.output_tokens)


class LLMCall(BaseModel):
    purpose: Literal["sql_generation", "chart_spec", "chart_repair"]
    model: str
    usage: TokenUsage
    latency_ms: float


class ChartSpec(BaseModel):
    chart_type: Literal["bar", "line", "pie", "table"]
    title: str = Field(min_length=1, max_length=120)
    x_key: str | None = None
    y_keys: list[str] = Field(default_factory=list)
    insight: str = Field(min_length=1, max_length=400)
    source: Literal["llm", "heuristic"] = "llm"

    @model_validator(mode="after")
    def _shape(self) -> ChartSpec:
        if self.chart_type != "table":
            if not self.x_key or not self.y_keys:
                raise ValueError(f"{self.chart_type} chart needs x_key and at least one y_key")
            if self.chart_type == "pie" and len(self.y_keys) != 1:
                raise ValueError("pie chart needs exactly one y_key")
        return self

    def column_errors(self, columns: list[tuple[str, str]]) -> list[str]:
        """Check keys against the real result columns [(name, pg_type)]; returns human-readable problems."""
        if self.chart_type == "table":
            return []
        types = dict(columns)
        errors = []
        if self.x_key not in types:
            errors.append(f"x_key '{self.x_key}' is not a result column (columns: {', '.join(types)})")
        for key in self.y_keys:
            if key not in types:
                errors.append(f"y_key '{key}' is not a result column (columns: {', '.join(types)})")
            elif types[key] not in NUMERIC_TYPES:
                errors.append(f"y_key '{key}' must be numeric but is {types[key]}")
        return errors


class AttemptRecord(BaseModel):
    attempt: int
    sql: str                               # exactly what the LLM produced
    executed_sql: str | None = None        # guardrail-normalised SQL that reached (or would reach) the DB
    stage: Literal["guardrail", "execution", "ok"]
    error: str | None = None               # exact text fed back to the generator
    violations: list[str] = Field(default_factory=list)
    limit_applied: bool = False
    generation_ms: float = 0.0
    validation_ms: float = 0.0
    execution_ms: float | None = None
    rows: int | None = None


StepName = Literal["cache_check", "schema_retrieval", "sql_generation", "ast_validation", "sql_execution",
                   "retry", "chart_spec", "complete"]


class StepEvent(BaseModel):
    step: StepName
    status: Literal["started", "completed", "failed"]
    attempt: int | None = None
    elapsed_ms: float | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class CacheInfo(BaseModel):
    hit: bool
    score: float | None = None             # cosine similarity of the matched question (1.0 = exact)
    matched_question: str | None = None
    exact: bool = False
    age_seconds: float | None = None
    best_score: float | None = None        # closest cached question on a miss (telemetry)
    saved_tokens: int = 0                  # LLM tokens the original run spent, not spent now
    enabled: bool = True


class AgentResult(BaseModel):
    status: Literal["success", "failed", "refused"]
    question: str
    message: str | None = None             # user-facing explanation when status != success
    sql: str | None = None                 # final executed SQL (guardrail-normalised, single line)
    sql_pretty: str | None = None          # the same statement, indented for display
    columns: list[dict[str, str]] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    limit_applied: bool = False
    chart: ChartSpec | None = None
    attempts: list[AttemptRecord] = Field(default_factory=list)
    retries: int = 0
    llm_calls: list[LLMCall] = Field(default_factory=list)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    estimated_cost_usd: float | None = None
    cache: CacheInfo | None = None
    retrieval: dict[str, Any] = Field(default_factory=dict)
    timings_ms: dict[str, float] = Field(default_factory=dict)
    model: str | None = None
