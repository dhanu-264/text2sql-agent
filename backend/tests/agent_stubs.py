"""Test doubles for the agent graph (no DB, no network)."""
from __future__ import annotations

from collections.abc import Callable
from datetime import date

from pydantic import SecretStr

from app.agent.graph import AgentDeps, AnalyticsAgent
from app.core.config import Settings
from app.llm.base import LLMProvider
from app.rag.retriever import FewShotMatch, RetrievalResult, RetrievedTable
from app.sandbox.executor import ColumnMeta, ExecutionError, ExecutionResult
from app.sandbox.guardrail import SqlGuardrail

CHART_JSON = ('{"chart_type": "bar", "title": "Organizations by country", "x_key": "country", '
              '"y_keys": ["orgs"], "insight": "US leads with 244 organizations."}')


def make_settings(**kw: object) -> Settings:
    return Settings(migration_admin_password=SecretStr("a"), readonly_agent_password=SecretStr("b"),
                    _env_file=None, **kw)  # type: ignore[arg-type]


class StubRetriever:
    def __init__(self, fail: bool = False) -> None:
        self.fail, self.questions = fail, []

    async def retrieve(self, question: str, **_: object) -> RetrievalResult:
        self.questions.append(question)
        if self.fail:
            raise RuntimeError("pgvector down")
        return RetrievalResult(
            question=question, embedding_model="stub:1", timings_ms={"embed": 0.1, "search": 0.2, "total": 0.3},
            tables=[RetrievedTable(name="organizations", score=0.9, reason="semantic",
                                   schema_text="TABLE organizations\n  id bigint PK\n  country char(2) NOT NULL")],
            examples=[FewShotMatch(question="How many organizations are there in each country?",
                                   sql="SELECT country, COUNT(*) FROM organizations GROUP BY country",
                                   difficulty="easy", score=0.8)])


ORG_RESULT = ExecutionResult([ColumnMeta("country", "bpchar"), ColumnMeta("orgs", "int8")],
                             [("US", 244), ("IN", 69), ("GB", 65)], False, 3.0)


class StubExecutor:
    """`responder(sql)` returns an ExecutionResult or raises ExecutionError."""

    def __init__(self, responder: Callable[[str], ExecutionResult] | None = None) -> None:
        self.responder = responder or (lambda sql: ORG_RESULT)
        self.executed: list[str] = []

    async def execute(self, sql: str) -> ExecutionResult:
        self.executed.append(sql)
        return self.responder(sql)


def make_agent(llm: LLMProvider, executor: StubExecutor | None = None, retriever: StubRetriever | None = None,
               cache=None, embedder=None, on_result=None, **settings_kw: object) -> tuple[AnalyticsAgent, StubExecutor, StubRetriever]:
    executor, retriever = executor or StubExecutor(), retriever or StubRetriever()
    deps = AgentDeps(retriever=retriever, llm=llm, guardrail=SqlGuardrail(), executor=executor,
                     settings=make_settings(**settings_kw), data_end=date(2026, 11, 30),
                     cache=cache, embedder=embedder, on_result=on_result)
    return AnalyticsAgent(deps), executor, retriever


def sql_block(sql: str) -> str:
    return f"```sql\n{sql}\n```"
