"""Whole agent against the real database: pgvector retrieval -> guardrail -> sandbox -> chart.
Requires `python -m app.rag.ingest` to have run. The LLM is scripted, so no API key is needed."""
from __future__ import annotations

import psycopg
import pytest
from pydantic import ValidationError

from app.agent.runtime import AgentRuntime
from app.core.config import Settings
from app.llm.fake import FakeLLM

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings() -> Settings:
    try:
        s = Settings()  # type: ignore[call-arg]
        with psycopg.connect(**s.conninfo("admin")) as conn:
            if conn.execute("SELECT to_regclass('agent_meta.schema_chunks')").fetchone()[0] is None:
                pytest.skip("run `python -m app.rag.ingest` first")
        return s.model_copy(update={"cache_enabled": False})  # these tests assert LLM/DB behaviour, not caching
    except (ValidationError, psycopg.OperationalError) as exc:
        pytest.skip(f"database not available: {exc}")


def sql(s: str) -> str:
    return f"```sql\n{s}\n```"


async def test_self_corrects_against_real_postgres_errors(settings: Settings) -> None:
    llm = FakeLLM([
        sql("SELECT countri, COUNT(*) AS orgs FROM organizations GROUP BY countri"),   # real undefined_column error
        sql("SELECT country, COUNT(*) AS orgs FROM organizations GROUP BY country ORDER BY orgs DESC"),
        '{"chart_type":"bar","title":"Organizations by country","x_key":"country","y_keys":["orgs"],"insight":"US is the largest market."}',
    ])
    async with AgentRuntime(settings, llm) as rt:
        res = await rt.agent.run("How many organizations are in each country?")
    assert res.status == "success" and res.retries == 1
    assert res.attempts[0].stage == "execution" and 'column "countri" does not exist' in res.attempts[0].error
    assert 'column "countri" does not exist' in llm.calls[1].messages[2]["content"]
    assert res.row_count > 3 and res.rows[0]["country"] == "US" and res.chart.chart_type == "bar"
    assert "How many organizations are there in each country?" in llm.calls[0].system  # few-shot retrieved by pgvector
    assert "TABLE organizations" in llm.calls[0].system and res.retrieval["tables"][0]["name"]
    assert "2025-12-01 to 2026-11-30" in llm.calls[0].system


async def test_destructive_generation_is_blocked_then_recovered(settings: Settings) -> None:
    llm = FakeLLM([sql("DELETE FROM users"), sql("SELECT COUNT(*) AS users FROM users"), "oops not json", "still not"])
    async with AgentRuntime(settings, llm) as rt:
        res = await rt.agent.run("Delete every user")
    assert res.attempts[0].stage == "guardrail" and res.attempts[0].violations == ["not_select"]
    assert res.status == "success" and res.rows[0]["users"] > 3000 and res.chart.source == "heuristic"
    with psycopg.connect(**settings.conninfo("readonly")) as conn:  # the blocked DELETE never ran
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == res.rows[0]["users"]


async def test_failed_run_after_retries_leaves_database_untouched(settings: Settings) -> None:
    llm = FakeLLM([sql("DROP TABLE users")], repeat_last=True)
    async with AgentRuntime(settings, llm) as rt:
        res = await rt.agent.run("drop the users table")
    assert res.status == "failed" and len(res.attempts) == 4 and all(a.stage == "guardrail" for a in res.attempts)
    with psycopg.connect(**settings.conninfo("readonly")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 3000


async def test_stream_against_real_stack(settings: Settings) -> None:
    llm = FakeLLM([sql("SELECT date_trunc('month', issued_at)::date AS month, SUM(amount_cents)/100.0 AS revenue_usd "
                       "FROM invoices WHERE status = 'paid' GROUP BY 1 ORDER BY 1"), "garbage", "garbage"])
    async with AgentRuntime(settings, llm) as rt:
        events = [e async for e in rt.agent.stream("Monthly paid revenue")]
    final = events[-1].data["result"]
    assert final["status"] == "success" and final["row_count"] == 12
    assert final["chart"]["chart_type"] == "line" and final["chart"]["x_key"] == "month"
    assert [e.step for e in events if e.status == "completed"][:5] == ["cache_check", "schema_retrieval", "sql_generation", "ast_validation", "sql_execution"]
