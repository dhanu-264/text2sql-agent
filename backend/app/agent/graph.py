"""LangGraph cyclic agent:

    retrieve -> generate -> validate(AST) -> execute -> chart -> finalize
                   ^            |   fail        | fail
                   |            v               v
                   +--------- retry <-----------+      (max `max_retries`, then graceful failure)

Every node emits StepEvents through LangGraph's custom stream writer; they are no-ops under `ainvoke`.
"""
from __future__ import annotations

import logging
import operator
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date
from collections.abc import Callable
from typing import Annotated, Any, Protocol, TypedDict

import httpx
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.agent.chart import generate_chart_spec
from app.agent.models import (AgentResult, AttemptRecord, CacheInfo, ChartSpec, LLMCall, StepEvent, StepName,
                              TokenUsage)
from app.agent.prompts import build_messages, build_system_prompt, extract_sql
from app.cache.semantic_cache import CacheHit, SemanticCache
from app.core.config import Settings
from app.llm.base import LLMProvider
from app.rag.embeddings import EmbeddingProvider
from app.rag.retriever import RetrievalResult
from app.sandbox.executor import ExecutionError, ExecutionResult
from app.sandbox.guardrail import GuardrailResult, SqlGuardrail, pretty_sql

log = logging.getLogger("agent")


class Retriever(Protocol):
    async def retrieve(self, question: str, *, vector: list[float] | None = None) -> RetrievalResult: ...


class Executor(Protocol):
    async def execute(self, sql: str) -> ExecutionResult: ...


@dataclass
class AgentDeps:
    retriever: Retriever
    llm: LLMProvider
    guardrail: SqlGuardrail
    executor: Executor
    settings: Settings
    data_end: date
    cache: SemanticCache | None = None
    embedder: EmbeddingProvider | None = None
    on_result: Callable[[AgentResult], None] | None = None


class AgentState(TypedDict, total=False):
    question: str
    query_vector: list[float] | None
    cache_hit: CacheHit | None
    cache_best: tuple[float, str] | None
    retrieval: RetrievalResult
    sql: str                                    # latest raw SQL from the LLM
    gen_ms: float
    refusal: str | None
    fatal: str | None                           # infrastructure failure (LLM/DB down) - no point retrying
    verdict: GuardrailResult | None
    validation_ms: float
    last_error: str | None
    retry_count: int
    exec_result: ExecutionResult | None
    chart: ChartSpec | None
    attempts: Annotated[list[AttemptRecord], operator.add]
    llm_calls: Annotated[list[LLMCall], operator.add]
    timings: Annotated[list[tuple[str, float]], operator.add]
    started_at: float
    result: AgentResult


def _ms(since: float) -> float:
    return round((time.perf_counter() - since) * 1000, 2)


def _emit(step: StepName, status: str, *, attempt: int | None = None, elapsed_ms: float | None = None,
          **data: Any) -> None:
    get_stream_writer()(StepEvent(step=step, status=status, attempt=attempt,  # type: ignore[arg-type]
                                  elapsed_ms=elapsed_ms, data=data).model_dump(mode="json"))


def _llm_call(purpose: str, resp: Any) -> LLMCall:
    return LLMCall(purpose=purpose, model=resp.model, latency_ms=resp.latency_ms,  # type: ignore[arg-type]
                   usage=TokenUsage(input_tokens=resp.input_tokens, output_tokens=resp.output_tokens))


def build_graph(deps: AgentDeps):  # noqa: C901 - one closure per node keeps the wiring in a single readable place
    max_retries = deps.settings.agent_max_retries

    async def cache_check(state: AgentState) -> AgentState:
        t = time.perf_counter()
        _emit("cache_check", "started")
        if deps.cache is None or deps.embedder is None:
            _emit("cache_check", "completed", elapsed_ms=_ms(t), hit=False, enabled=False)
            return {"timings": [("cache_check", _ms(t))]}
        vector: list[float] | None = None
        hit: CacheHit | None = None
        best: tuple[float, str] | None = None
        try:
            vector = (await deps.embedder.embed([state["question"]], kind="query"))[0]
            looked = await deps.cache.lookup(state["question"], vector)
            hit = looked.hit
            if looked.best_score is not None:
                best = (looked.best_score, looked.best_question or "")
        except Exception:  # noqa: BLE001 - the cache is an optimisation; never fail the query because of it
            log.warning("cache check failed; continuing without cache", exc_info=True)
        ms = _ms(t)
        if hit is not None:
            _emit("cache_check", "completed", elapsed_ms=ms, hit=True, enabled=True, score=round(hit.score, 4),
                  matched_question=hit.matched_question, exact=hit.exact, age_seconds=round(hit.age_seconds, 1))
        else:
            _emit("cache_check", "completed", elapsed_ms=ms, hit=False, enabled=True,
                  best_score=round(best[0], 4) if best else None, closest_question=best[1] if best else None)
        return {"query_vector": vector, "cache_hit": hit, "cache_best": best, "timings": [("cache_check", ms)]}

    async def retrieve(state: AgentState) -> AgentState:
        t = time.perf_counter()
        _emit("schema_retrieval", "started")
        try:
            retrieval = await deps.retriever.retrieve(state["question"], vector=state.get("query_vector"))
        except Exception as exc:  # noqa: BLE001
            msg = f"schema retrieval failed: {type(exc).__name__}"
            log.exception("retrieval failed")
            _emit("schema_retrieval", "failed", elapsed_ms=_ms(t), error=msg)
            return {"fatal": msg, "timings": [("schema_retrieval", _ms(t))]}
        _emit("schema_retrieval", "completed", elapsed_ms=_ms(t),
              tables=[{"name": x.name, "score": x.score, "reason": x.reason} for x in retrieval.tables],
              examples=[{"question": e.question, "score": e.score, "difficulty": e.difficulty} for e in retrieval.examples],
              embedding_model=retrieval.embedding_model, timings_ms=retrieval.timings_ms)
        return {"retrieval": retrieval, "timings": [("schema_retrieval", _ms(t))]}

    async def generate(state: AgentState) -> AgentState:
        attempt = state.get("retry_count", 0) + 1
        t = time.perf_counter()
        _emit("sql_generation", "started", attempt=attempt)
        try:
            resp = await deps.llm.complete(
                build_system_prompt(state["retrieval"], deps.data_end),
                build_messages(state["question"], state.get("attempts", [])),
                max_tokens=deps.settings.llm_max_tokens, temperature=deps.settings.llm_temperature)
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            msg = f"The language model is unavailable ({type(exc).__name__})."
            _emit("sql_generation", "failed", attempt=attempt, elapsed_ms=_ms(t), error=msg)
            return {"fatal": msg, "timings": [("sql_generation", _ms(t))]}
        gen_ms = _ms(t)
        sql, refusal = extract_sql(resp.text)
        _emit("sql_generation", "completed", attempt=attempt, elapsed_ms=gen_ms, sql=sql, refusal=refusal,
              model=resp.model, input_tokens=resp.input_tokens, output_tokens=resp.output_tokens)
        return {"sql": sql or "", "refusal": refusal if not sql else None, "gen_ms": gen_ms,
                "llm_calls": [_llm_call("sql_generation", resp)], "timings": [("sql_generation", gen_ms)]}

    async def validate(state: AgentState) -> AgentState:
        attempt = state.get("retry_count", 0) + 1
        sql = state.get("sql", "")
        t = time.perf_counter()
        _emit("ast_validation", "started", attempt=attempt)
        verdict = deps.guardrail.validate(sql) if sql else None
        ms = _ms(t)
        if verdict is None:  # the model produced neither SQL nor a refusal
            error = "No SQL was returned. Reply with exactly one ```sql block."
            _emit("ast_validation", "failed", attempt=attempt, elapsed_ms=ms, allowed=False, violations=[], error=error)
            rec = AttemptRecord(attempt=attempt, sql="", stage="guardrail", error=error,
                                generation_ms=state.get("gen_ms", 0.0), validation_ms=ms)
            return {"verdict": None, "last_error": error, "attempts": [rec], "timings": [("ast_validation", ms)]}
        if not verdict.allowed:
            error = verdict.error_message()
            _emit("ast_validation", "failed", attempt=attempt, elapsed_ms=ms, allowed=False, error=error,
                  violations=[{"code": str(v.code), "message": v.message} for v in verdict.violations])
            rec = AttemptRecord(attempt=attempt, sql=sql, stage="guardrail", error=error,
                                violations=[str(v.code) for v in verdict.violations],
                                generation_ms=state.get("gen_ms", 0.0), validation_ms=ms)
            return {"verdict": verdict, "last_error": error, "attempts": [rec], "timings": [("ast_validation", ms)]}
        _emit("ast_validation", "completed", attempt=attempt, elapsed_ms=ms, allowed=True, sql=verdict.sql,
              limit_applied=verdict.limit_applied, tables=list(verdict.tables))
        return {"verdict": verdict, "validation_ms": ms, "last_error": None, "timings": [("ast_validation", ms)]}

    async def execute(state: AgentState) -> AgentState:
        attempt = state.get("retry_count", 0) + 1
        verdict = state["verdict"]
        assert verdict is not None and verdict.sql is not None
        t = time.perf_counter()
        _emit("sql_execution", "started", attempt=attempt)
        base = dict(attempt=attempt, sql=state["sql"], executed_sql=verdict.sql, limit_applied=verdict.limit_applied,
                    generation_ms=state.get("gen_ms", 0.0), validation_ms=state.get("validation_ms", 0.0))
        try:
            result = await deps.executor.execute(verdict.sql)
        except ExecutionError as exc:
            ms = _ms(t)
            error = f"PostgreSQL error: {exc.message}"
            _emit("sql_execution", "failed", attempt=attempt, elapsed_ms=ms, error=error, kind=exc.kind, sqlstate=exc.sqlstate)
            return {"exec_result": None, "last_error": error, "timings": [("sql_execution", ms)],
                    "attempts": [AttemptRecord(stage="execution", error=error, execution_ms=ms, **base)]}
        ms = _ms(t)
        _emit("sql_execution", "completed", attempt=attempt, elapsed_ms=ms, row_count=result.row_count,
              truncated=result.truncated, columns=[{"name": c.name, "type": c.type} for c in result.columns])
        return {"exec_result": result, "last_error": None, "timings": [("sql_execution", ms)],
                "attempts": [AttemptRecord(stage="ok", execution_ms=ms, rows=result.row_count, **base)]}

    async def retry(state: AgentState) -> AgentState:
        n = state.get("retry_count", 0) + 1
        failed = state["attempts"][-1]
        _emit("retry", "completed", attempt=n + 1, retry=n, max_retries=max_retries, stage=failed.stage,
              error=failed.error, failed_sql=failed.sql)
        return {"retry_count": n}

    async def chart(state: AgentState) -> AgentState:
        t = time.perf_counter()
        _emit("chart_spec", "started")
        spec, calls = await generate_chart_spec(deps.llm, state["question"], state["exec_result"])  # type: ignore[arg-type]
        ms = _ms(t)
        _emit("chart_spec", "completed", elapsed_ms=ms, spec=spec.model_dump(mode="json"))
        return {"chart": spec, "llm_calls": calls, "timings": [("chart_spec", ms)]}

    async def finalize(state: AgentState) -> AgentState:
        result = _build_result(state, deps)
        if (result.status == "success" and state.get("cache_hit") is None and deps.cache is not None
                and state.get("query_vector") is not None):
            await deps.cache.store(state["question"], state["query_vector"], result.model_dump(mode="json"))  # type: ignore[arg-type]
        if deps.on_result is not None:
            try:
                deps.on_result(result)
            except Exception:  # noqa: BLE001
                log.exception("result observer failed")
        _emit("complete", "completed" if result.status == "success" else "failed",
              elapsed_ms=result.timings_ms.get("total"), result=result.model_dump(mode="json"))
        log.info("agent run", extra={"ctx": {"status": result.status, "retries": result.retries,
                                             "cache_hit": bool(result.cache and result.cache.hit),
                                             "tokens": result.usage.model_dump(), "total_ms": result.timings_ms.get("total")}})
        return {"result": result}

    # ---------------------------------------------------------------- routing
    def after_cache(state: AgentState) -> str:
        return "finalize" if state.get("cache_hit") is not None else "retrieve"

    def after_retrieve(state: AgentState) -> str:
        return "finalize" if state.get("fatal") else "generate"

    def after_generate(state: AgentState) -> str:
        return "finalize" if state.get("fatal") or state.get("refusal") else "validate"

    def after_validate(state: AgentState) -> str:
        v = state.get("verdict")
        if v is not None and v.allowed:
            return "execute"
        return "retry" if state.get("retry_count", 0) < max_retries else "finalize"

    def after_execute(state: AgentState) -> str:
        if state.get("exec_result") is not None:
            return "chart"
        return "retry" if state.get("retry_count", 0) < max_retries else "finalize"

    g = StateGraph(AgentState)
    for name, fn in (("cache_check", cache_check), ("retrieve", retrieve), ("generate", generate), ("validate", validate), ("execute", execute),
                     ("retry", retry), ("chart", chart), ("finalize", finalize)):
        g.add_node(name, fn)
    g.add_edge(START, "cache_check")
    g.add_conditional_edges("cache_check", after_cache, {"retrieve": "retrieve", "finalize": "finalize"})
    g.add_conditional_edges("retrieve", after_retrieve, {"generate": "generate", "finalize": "finalize"})
    g.add_conditional_edges("generate", after_generate, {"validate": "validate", "finalize": "finalize"})
    g.add_conditional_edges("validate", after_validate, {"execute": "execute", "retry": "retry", "finalize": "finalize"})
    g.add_conditional_edges("execute", after_execute, {"chart": "chart", "retry": "retry", "finalize": "finalize"})
    g.add_edge("retry", "generate")
    g.add_edge("chart", "finalize")
    g.add_edge("finalize", END)
    return g.compile()


def _build_result(state: AgentState, deps: AgentDeps) -> AgentResult:
    hit = state.get("cache_hit")
    if hit is not None:
        return _cached_result(state, hit)
    attempts = state.get("attempts", [])
    calls = state.get("llm_calls", [])
    usage = TokenUsage()
    for c in calls:
        usage = usage + c.usage
    timings: dict[str, float] = {}
    for name, ms in state.get("timings", []):
        timings[name] = round(timings.get(name, 0.0) + ms, 2)
    timings["total"] = _ms(state["started_at"])
    retrieval = state.get("retrieval")
    common: dict[str, Any] = dict(
        question=state["question"], attempts=attempts, retries=state.get("retry_count", 0), llm_calls=calls,
        usage=usage, timings_ms=timings, model=deps.llm.model, estimated_cost_usd=_cost(usage, deps.settings),
        cache=_miss_info(state, deps),
        retrieval={"tables": [{"name": t.name, "score": t.score, "reason": t.reason} for t in retrieval.tables],
                   "examples": [{"question": e.question, "score": e.score} for e in retrieval.examples],
                   "embedding_model": retrieval.embedding_model} if retrieval else {},
    )
    if state.get("fatal"):
        return AgentResult(status="failed", message=state["fatal"], **common)
    if state.get("refusal"):
        return AgentResult(status="refused", message=f"I can't answer that with this database: {state['refusal']}", **common)
    res = state.get("exec_result")
    if res is not None:
        ok = attempts[-1]
        return AgentResult(
            status="success", sql=ok.executed_sql, sql_pretty=pretty_sql(ok.executed_sql) if ok.executed_sql else None, columns=[{"name": c.name, "type": c.type} for c in res.columns],
            rows=res.to_records(), row_count=res.row_count, truncated=res.truncated, limit_applied=ok.limit_applied,
            chart=state.get("chart"), **common)
    last = attempts[-1] if attempts else None
    detail = f" Last error: {last.error}" if last and last.error else ""
    return AgentResult(
        status="failed", sql=last.sql if last else None,
        message=f"I could not produce a valid query after {len(attempts)} attempt(s).{detail}", **common)


def _cost(usage: TokenUsage, settings: Settings) -> float | None:
    pin, pout = settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok
    if pin is None or pout is None:
        return None
    return round((usage.input_tokens * pin + usage.output_tokens * pout) / 1_000_000, 6)


def _miss_info(state: AgentState, deps: AgentDeps) -> CacheInfo:
    best = state.get("cache_best")
    return CacheInfo(hit=False, enabled=deps.cache is not None, best_score=round(best[0], 4) if best else None)


def _cached_result(state: AgentState, hit: CacheHit) -> AgentResult:
    """Rebuild the stored result for this request: zero LLM spend, current question, cache provenance."""
    stored = AgentResult.model_validate(hit.payload)
    timings = {name: round(ms, 2) for name, ms in state.get("timings", [])}
    timings["total"] = _ms(state["started_at"])
    return stored.model_copy(update={
        "question": state["question"], "usage": TokenUsage(), "llm_calls": [], "estimated_cost_usd": 0.0 if stored.estimated_cost_usd is not None else None,
        "timings_ms": timings, "retries": stored.retries,
        "cache": CacheInfo(hit=True, score=round(hit.score, 4), matched_question=hit.matched_question, exact=hit.exact,
                           age_seconds=round(hit.age_seconds, 1),
                           saved_tokens=stored.usage.input_tokens + stored.usage.output_tokens)})


class AnalyticsAgent:
    """Facade used by the API layer and the evaluation harness."""

    def __init__(self, deps: AgentDeps) -> None:
        self.deps = deps
        self._graph = build_graph(deps)

    def _initial(self, question: str) -> AgentState:
        return {"question": question, "retry_count": 0, "attempts": [], "llm_calls": [], "timings": [],
                "started_at": time.perf_counter()}

    async def run(self, question: str) -> AgentResult:
        final = await self._graph.ainvoke(self._initial(question), {"recursion_limit": 60})
        return final["result"]

    async def stream(self, question: str) -> AsyncIterator[StepEvent]:
        async for payload in self._graph.astream(self._initial(question), {"recursion_limit": 60}, stream_mode="custom"):
            yield StepEvent.model_validate(payload)
