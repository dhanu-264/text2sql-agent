from __future__ import annotations

import fakeredis.aioredis
import numpy as np
import pytest

from app.agent.models import AgentResult
from app.cache.semantic_cache import SemanticCache
from app.llm.fake import FakeLLM
from app.observability.metrics import Metrics
from app.rag.embeddings import LocalHashEmbeddings
from tests.agent_stubs import CHART_JSON, StubExecutor, StubRetriever, make_agent, sql_block

Q = "How many organizations are in each country?"
GOOD = "SELECT country, COUNT(*) AS orgs FROM organizations GROUP BY country ORDER BY orgs DESC"


class MappedEmbedder(LocalHashEmbeddings):
    """Embeds chosen questions to hand-picked vectors so semantic (non-exact) hits are deterministic."""
    name, model = "mapped", "m1"

    def __init__(self, table: dict[str, list[float]]) -> None:
        super().__init__()
        self.table = table

    async def embed(self, texts, kind="document"):
        return [self.table.get(t, self._vector(t)) for t in texts]


def cosine_vec(cos: float) -> list[float]:
    v = np.zeros(768, dtype=np.float32)
    v[0], v[1] = cos, (1 - cos * cos) ** 0.5
    return v.tolist()


def unit0() -> list[float]:
    v = np.zeros(768, dtype=np.float32)
    v[0] = 1.0
    return v.tolist()


def cache_for(redis, embedder, **kw) -> SemanticCache:
    return SemanticCache(redis, threshold=0.95, embedding_tag=f"{embedder.name}:{embedder.model}", **kw)


async def test_miss_then_exact_hit_skips_llm_retrieval_and_database() -> None:
    redis, emb = fakeredis.aioredis.FakeRedis(), LocalHashEmbeddings()
    llm = FakeLLM([sql_block(GOOD), CHART_JSON])
    agent, executor, retriever = make_agent(llm, cache=cache_for(redis, emb), embedder=emb)

    first = await agent.run(Q)
    assert first.status == "success" and first.cache.hit is False and first.cache.enabled
    assert len(llm.calls) == 2 and len(executor.executed) == 1

    second = await agent.run(Q)
    assert second.status == "success" and second.cache.hit and second.cache.exact and second.cache.score == 1.0
    assert (len(llm.calls), len(executor.executed), len(retriever.questions)) == (2, 1, 1)   # nothing re-ran
    assert second.sql == first.sql and second.rows == first.rows and second.chart == first.chart
    assert second.usage.input_tokens == 0 and second.llm_calls == []
    assert second.cache.saved_tokens == first.usage.input_tokens + first.usage.output_tokens > 0
    assert second.timings_ms["total"] < first.timings_ms["total"] * 5 and "schema_retrieval" not in second.timings_ms


async def test_semantic_hit_for_a_paraphrase_returns_current_question_with_provenance() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    para = "Count the organisations per country"
    emb = MappedEmbedder({Q: unit0(), para: cosine_vec(0.97)})
    agent, _, _ = make_agent(FakeLLM([sql_block(GOOD), CHART_JSON]), cache=cache_for(redis, emb), embedder=emb)
    await agent.run(Q)
    res = await agent.run(para)
    assert res.cache.hit and not res.cache.exact and res.cache.score == pytest.approx(0.97, abs=1e-3)
    assert res.question == para and res.cache.matched_question == Q


async def test_near_miss_reports_best_score_and_runs_the_full_pipeline() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    other = "Which marketing channel costs the most?"
    emb = MappedEmbedder({Q: unit0(), other: cosine_vec(0.90)})
    llm = FakeLLM([sql_block(GOOD), CHART_JSON, sql_block(GOOD), CHART_JSON])
    agent, executor, _ = make_agent(llm, cache=cache_for(redis, emb), embedder=emb)
    await agent.run(Q)
    res = await agent.run(other)
    assert not res.cache.hit and res.cache.best_score == pytest.approx(0.90, abs=1e-3) and len(executor.executed) == 2


async def test_stream_events_for_hit_and_miss() -> None:
    redis, emb = fakeredis.aioredis.FakeRedis(), LocalHashEmbeddings()
    agent, _, _ = make_agent(FakeLLM([sql_block(GOOD), CHART_JSON]), cache=cache_for(redis, emb), embedder=emb)
    miss = [e async for e in agent.stream(Q)]
    first = next(e for e in miss if e.step == "cache_check" and e.status == "completed")
    assert first.data["hit"] is False and first.data["enabled"] is True
    hit = [e async for e in agent.stream(Q)]
    assert [(e.step, e.status) for e in hit if e.status != "started"] == [("cache_check", "completed"), ("complete", "completed")]
    ck = next(e for e in hit if e.step == "cache_check" and e.status == "completed")
    assert ck.data["hit"] is True and ck.data["exact"] is True and ck.data["matched_question"] == Q
    assert hit[-1].data["result"]["cache"]["hit"] is True and hit[-1].data["result"]["rows"][0]["country"] == "US"


@pytest.mark.parametrize("script", [["UNANSWERABLE: not analytics"], [sql_block("SELECT * FROM customers")]])
async def test_refused_and_failed_runs_are_never_cached(script) -> None:
    redis, emb = fakeredis.aioredis.FakeRedis(), LocalHashEmbeddings()
    cache = cache_for(redis, emb)
    agent, _, _ = make_agent(FakeLLM(script, repeat_last=True), cache=cache, embedder=emb)
    res = await agent.run("some question")
    assert res.status in {"refused", "failed"} and await cache.size() == 0


async def test_cache_outage_fails_open_and_query_still_succeeds() -> None:
    from tests.test_semantic_cache import BrokenRedis
    emb = LocalHashEmbeddings()
    cache = SemanticCache(BrokenRedis(), embedding_tag="local:hash-v1")  # type: ignore[arg-type]
    agent, _, _ = make_agent(FakeLLM([sql_block(GOOD), CHART_JSON]), cache=cache, embedder=emb)
    res = await agent.run(Q)
    assert res.status == "success" and res.cache.hit is False


async def test_embedder_outage_fails_open_for_the_cache_step() -> None:
    class DownEmbedder(LocalHashEmbeddings):
        async def embed(self, texts, kind="document"):
            raise ConnectionError("embedding api down")

    redis = fakeredis.aioredis.FakeRedis()
    agent, _, _ = make_agent(FakeLLM([sql_block(GOOD), CHART_JSON]), cache=cache_for(redis, LocalHashEmbeddings()),
                             embedder=DownEmbedder())
    assert (await agent.run(Q)).status == "success"


async def test_cache_disabled_marks_result_and_emits_disabled_step() -> None:
    agent, _, _ = make_agent(FakeLLM([sql_block(GOOD), CHART_JSON]))
    events = [e async for e in agent.stream(Q)]
    assert events[1].step == "cache_check" and events[1].data == {"hit": False, "enabled": False}
    assert events[-1].data["result"]["cache"] == {"hit": False, "enabled": False, "score": None, "matched_question": None,
                                                  "exact": False, "age_seconds": None, "best_score": None, "saved_tokens": 0}


async def test_cost_estimation_and_metrics_hook() -> None:
    redis, emb = fakeredis.aioredis.FakeRedis(), LocalHashEmbeddings()
    metrics = Metrics()
    llm = FakeLLM([sql_block("SELECT * FROM customers"), sql_block(GOOD), CHART_JSON])
    agent, _, _ = make_agent(llm, cache=cache_for(redis, emb), embedder=emb, on_result=metrics.observe,
                             llm_price_input_per_mtok=1.0, llm_price_output_per_mtok=2.0)
    first = await agent.run(Q)
    expected = (first.usage.input_tokens * 1.0 + first.usage.output_tokens * 2.0) / 1e6
    assert first.estimated_cost_usd == pytest.approx(expected, abs=1e-6) and first.estimated_cost_usd > 0
    second = await agent.run(Q)
    assert second.estimated_cost_usd == 0.0
    text = metrics.render().decode()
    assert 't2s_queries_total{cache="miss",status="success"} 1.0' in text
    assert 't2s_queries_total{cache="hit",status="success"} 1.0' in text
    assert 't2s_guardrail_violations_total{code="forbidden_table"} 1.0' in text     # the blocked first attempt
    assert "t2s_agent_retries_total 1.0" in text and 't2s_sql_attempts_total{stage="guardrail"} 1.0' in text
    assert 't2s_llm_tokens_total{direction="input",purpose="sql_generation"}' in text
    assert "t2s_llm_cost_usd_total" in text and 't2s_step_latency_seconds_count{step="cache_check"} 2.0' in text


async def test_result_observer_errors_never_break_the_query() -> None:
    def boom(_: AgentResult) -> None:
        raise RuntimeError("metrics backend down")

    agent, _, _ = make_agent(FakeLLM([sql_block(GOOD), CHART_JSON]), on_result=boom)
    assert (await agent.run(Q)).status == "success"


def test_cache_fingerprint_changes_with_model_prompts_and_row_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent import runtime
    base = runtime.cache_fingerprint("gpt-x", 500)
    assert base == runtime.cache_fingerprint("gpt-x", 500) and len(base) == 8
    assert base != runtime.cache_fingerprint("claude-y", 500) and base != runtime.cache_fingerprint("gpt-x", 100)
    monkeypatch.setattr(runtime, "SYSTEM_TEMPLATE", runtime.SYSTEM_TEMPLATE + " one more rule")
    assert runtime.cache_fingerprint("gpt-x", 500) != base   # editing the prompt invalidates cached answers
