from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager

import fakeredis.aioredis
import httpx
import pytest
from pydantic import SecretStr

from app.api.main import create_app
from app.cache.semantic_cache import SemanticCache
from app.core.config import Settings
from app.core.context import request_id_var
from app.llm.fake import FakeLLM
from app.observability.metrics import Metrics
from app.rag.embeddings import LocalHashEmbeddings
from tests.agent_stubs import CHART_JSON, make_agent, make_settings, sql_block
from tests.test_semantic_cache import BrokenRedis

Q = "How many organizations are in each country?"
GOOD = "SELECT country, COUNT(*) AS orgs FROM organizations GROUP BY country ORDER BY orgs DESC"


class SlowLLM(FakeLLM):
    def __init__(self, script, delay: float) -> None:
        super().__init__(script, repeat_last=True)
        self.delay = delay

    async def complete(self, *a, **k):
        await asyncio.sleep(self.delay)
        return await super().complete(*a, **k)


class TestRuntime:
    """Minimal RuntimeLike backed by stubs + fakeredis."""
    __test__ = False

    def __init__(self, settings: Settings, llm, redis, pg_ok: bool = True) -> None:
        emb = LocalHashEmbeddings()
        self.settings, self.redis, self.metrics, self.pg_ok = settings, redis, Metrics(), pg_ok
        self.cache = SemanticCache(redis, threshold=0.95, embedding_tag="local:hash-v1", namespace="api")
        self.agent, _, _ = make_agent(llm, cache=self.cache, embedder=emb, on_result=self.metrics.observe)
        self.agent.deps.settings = settings

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None: ...

    async def health(self):
        redis_ok = None if self.redis is None else await self.cache.ping()
        return {"postgres": self.pg_ok, "redis": redis_ok}


@asynccontextmanager
async def running(llm=None, redis=None, pg_ok=True, **settings_kw):
    settings_kw.setdefault("rate_limit_per_minute", 0)
    settings = make_settings(**settings_kw)
    llm = llm or FakeLLM([lambda s, m: CHART_JSON if s.startswith("You turn") else sql_block(GOOD)], repeat_last=True)
    redis = redis if redis is not None else fakeredis.aioredis.FakeRedis()
    holder: dict = {}

    def factory(s):
        holder["rt"] = TestRuntime(s, llm, redis, pg_ok)
        return holder["rt"]

    app = create_app(factory, settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client, holder["rt"], app


def parse_sse(text: str) -> tuple[list[tuple[str, dict]], list[str]]:
    events, comments = [], []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if block.startswith(":"):
            comments.append(block)
            continue
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((fields["event"], json.loads(fields["data"])))
    return events, comments


# ------------------------------------------------------------------ plain endpoints
async def test_health_ok_degraded_and_down() -> None:
    async with running() as (c, rt, _):
        body = (await c.get("/api/health")).json()
        assert body["status"] == "ok" and body["postgres"] and body["redis"] and body["cache_enabled"] and body["cache_entries"] == 0
        assert body["llm_provider"] == "openai" and body["llm_model"] == "fake-1"
    async with running(redis=BrokenRedis()) as (c, _, _):
        assert (await c.get("/api/health")).json()["status"] == "degraded"
    async with running(pg_ok=False) as (c, _, _):
        r = await c.get("/api/health")
        assert r.status_code == 503 and r.json()["status"] == "down"


async def test_examples_endpoint() -> None:
    async with running() as (c, _, _):
        qs = (await c.get("/api/examples")).json()["questions"]
        assert len(qs) >= 5 and all(isinstance(q, str) for q in qs)


async def test_json_query_returns_agent_result_and_request_id() -> None:
    async with running() as (c, _, _):
        r = await c.post("/api/query", json={"question": Q})
        assert r.status_code == 200 and len(r.headers["x-request-id"]) == 32
        body = r.json()
        assert body["status"] == "success" and body["rows"][0]["country"] == "US" and body["chart"]["chart_type"] == "bar"
        assert body["cache"]["hit"] is False and body["usage"]["input_tokens"] > 0
        again = (await c.post("/api/query", json={"question": Q})).json()
        assert again["cache"]["hit"] is True and again["usage"]["input_tokens"] == 0
    assert request_id_var.get() is None  # context reset after the request


async def test_request_id_is_echoed_when_valid_and_replaced_when_not() -> None:
    async with running() as (c, _, _):
        ok = await c.get("/api/examples", headers={"X-Request-ID": "trace-abc-12345"})
        assert ok.headers["x-request-id"] == "trace-abc-12345"
        bad = await c.get("/api/examples", headers={"X-Request-ID": "bad id with spaces & <script>"})
        assert bad.headers["x-request-id"] != "bad id with spaces & <script>" and len(bad.headers["x-request-id"]) == 32


@pytest.mark.parametrize("payload", [{}, {"question": ""}, {"question": "hi"}, {"question": "x" * 501},
                                     {"question": "bad \x00 control"}, {"question": "   "}, {"question": 123}])
async def test_question_validation(payload) -> None:
    async with running() as (c, _, _):
        assert (await c.post("/api/query", json=payload)).status_code == 422
        assert (await c.post("/api/query/stream", json=payload)).status_code == 422


# ------------------------------------------------------------------ SSE
async def test_stream_emits_named_step_events_then_complete() -> None:
    async with running() as (c, _, _):
        r = await c.post("/api/query/stream", json={"question": Q})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"].startswith("no-cache") and r.headers["x-accel-buffering"] == "no"
    events, comments = parse_sse(r.text)
    assert comments[0] == ": stream-open"
    done = [name for name, d in events if d["status"] != "started"]
    assert done == ["cache_check", "schema_retrieval", "sql_generation", "ast_validation", "sql_execution", "chart_spec", "complete"]
    assert all(d["step"] == name for name, d in events)
    final = events[-1][1]
    assert final["data"]["result"]["status"] == "success" and final["data"]["result"]["row_count"] == 3


async def test_stream_second_request_is_a_cache_hit_with_two_steps() -> None:
    async with running() as (c, rt, _):
        await c.post("/api/query/stream", json={"question": Q})
        events, _ = parse_sse((await c.post("/api/query/stream", json={"question": Q})).text)
        done = [n for n, d in events if d["status"] != "started"]
        assert done == ["cache_check", "complete"]
        assert events[-1][1]["data"]["result"]["cache"]["hit"] is True


async def test_keepalive_comments_are_sent_without_killing_the_stream() -> None:
    llm = SlowLLM([lambda s, m: CHART_JSON if s.startswith("You turn") else sql_block(GOOD)], delay=0.3)
    async with running(llm=llm, api_keepalive_seconds=0.05) as (c, _, _):
        events, comments = parse_sse((await c.post("/api/query/stream", json={"question": Q})).text)
    assert sum(cm == ": keepalive" for cm in comments) >= 3
    assert events[-1][0] == "complete" and events[-1][1]["data"]["result"]["status"] == "success"


async def test_stream_timeout_emits_error_event_and_json_returns_504() -> None:
    llm = SlowLLM([sql_block(GOOD)], delay=1.0)
    async with running(llm=llm, api_request_timeout_seconds=0.2) as (c, _, _):
        events, _ = parse_sse((await c.post("/api/query/stream", json={"question": Q})).text)
        assert events[-1][0] == "error" and "too long" in events[-1][1]["message"]
        r = await c.post("/api/query", json={"question": Q})
        assert r.status_code == 504 and "request_id" in r.json()


async def test_unexpected_agent_error_becomes_error_event_and_releases_the_slot() -> None:
    async with running(max_concurrent_queries=1, queue_wait_seconds=0.3) as (c, rt, _):
        real_stream = rt.agent.stream
        calls = {"n": 0}

        async def flaky(question):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("kaboom")
                yield  # pragma: no cover
            async for ev in real_stream(question):
                yield ev

        rt.agent.stream = flaky  # type: ignore[method-assign]
        first, _ = parse_sse((await c.post("/api/query/stream", json={"question": Q})).text)
        assert first[-1][0] == "error" and "kaboom" not in json.dumps(first[-1][1])  # no internals leaked
        second, _ = parse_sse((await c.post("/api/query/stream", json={"question": Q})).text)  # slot was released
        assert second[-1][0] == "complete"


# ------------------------------------------------------------------ protection
async def test_rate_limit_returns_429_with_retry_after_and_counts_metric() -> None:
    async with running(rate_limit_per_minute=3) as (c, rt, _):
        assert (await c.get("/api/examples")).status_code == 200  # only query endpoints are limited
        codes = [(await c.post("/api/query", json={"question": f"{Q} {i}"})).status_code for i in range(5)]
        assert codes == [200, 200, 200, 429, 429]
        r = await c.post("/api/query", json={"question": Q})
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and "Rate limit" in r.json()["detail"]
        assert "t2s_rate_limited_total 3.0" in (await c.get("/metrics")).text


async def test_rate_limit_uses_forwarded_ip_only_when_trusted() -> None:
    for trust, expected in ((False, [200, 429, 429]), (True, [200, 200, 200])):
        async with running(trust_proxy_headers=trust, rate_limit_per_minute=1) as (c, rt, app):
            codes = [(await c.post("/api/query", json={"question": f"{Q} {i}"}, headers={"X-Forwarded-For": f"10.0.0.{i}, 1.1.1.1"})).status_code
                     for i in range(3)]
            assert codes == expected, (trust, codes)


async def test_rate_limiter_fails_open_when_redis_is_down() -> None:
    from app.api.ratelimit import RateLimiter
    assert (await RateLimiter(BrokenRedis(), 1).check("ip")).allowed  # type: ignore[arg-type]
    assert (await RateLimiter(None, 1).check("ip")).allowed and (await RateLimiter(fakeredis.aioredis.FakeRedis(), 0).check("ip")).allowed


async def test_concurrency_limit_serialises_and_busy_returns_503() -> None:
    llm = SlowLLM([lambda s, m: CHART_JSON if s.startswith("You turn") else sql_block(GOOD)], delay=0.15)
    async with running(llm=llm, max_concurrent_queries=1, queue_wait_seconds=5) as (c, _, _):
        t = time.perf_counter()
        rs = await asyncio.gather(c.post("/api/query", json={"question": f"{Q} a"}), c.post("/api/query", json={"question": f"{Q} b"}))
        assert [r.status_code for r in rs] == [200, 200] and time.perf_counter() - t >= 0.55   # 2 runs x (sql + chart) x 0.15
    async with running(llm=llm, max_concurrent_queries=1, queue_wait_seconds=0.05) as (c, _, _):
        rs = await asyncio.gather(c.post("/api/query", json={"question": f"{Q} a"}), c.post("/api/query", json={"question": f"{Q} b"}))
        assert sorted(r.status_code for r in rs) == [200, 503]
        assert next(r for r in rs if r.status_code == 503).headers["retry-after"] == "5"


async def test_admin_cache_flush_requires_token() -> None:
    async with running() as (c, _, _):  # no ADMIN_TOKEN configured -> disabled
        assert (await c.delete("/api/cache", headers={"X-Admin-Token": "anything"})).status_code == 403
    async with running(admin_token=SecretStr("s3cret")) as (c, rt, _):
        await c.post("/api/query", json={"question": Q})
        assert await rt.cache.size() == 1
        assert (await c.delete("/api/cache")).status_code == 403
        assert (await c.delete("/api/cache", headers={"X-Admin-Token": "wrong"})).status_code == 403
        ok = await c.delete("/api/cache", headers={"X-Admin-Token": "s3cret"})
        assert ok.status_code == 200 and ok.json()["removed_keys"] > 0 and await rt.cache.size() == 0
        assert (await c.post("/api/query", json={"question": Q})).json()["cache"]["hit"] is False


async def test_cors_allows_only_configured_origins() -> None:
    async with running(cors_origins="http://app.example") as (c, _, _):
        pre = await c.options("/api/query/stream", headers={"Origin": "http://app.example", "Access-Control-Request-Method": "POST",
                                                            "Access-Control-Request-Headers": "content-type"})
        assert pre.headers["access-control-allow-origin"] == "http://app.example"
        evil = await c.options("/api/query/stream", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
        assert "access-control-allow-origin" not in evil.headers


async def test_metrics_endpoint_reflects_traffic() -> None:
    async with running() as (c, _, _):
        await c.post("/api/query", json={"question": Q})
        await c.post("/api/query", json={"question": Q})
        text = (await c.get("/metrics")).text
    assert 't2s_queries_total{cache="miss",status="success"} 1.0' in text and 't2s_queries_total{cache="hit",status="success"} 1.0' in text
    assert "t2s_query_latency_seconds_bucket" in text and 't2s_llm_tokens_total{direction="input",purpose="sql_generation"}' in text


# ------------------------------------------------------------------ Phase 7: demo mode + benchmark endpoint
async def test_examples_in_demo_mode_are_questions_the_simulated_model_knows() -> None:
    from app.eval.golden import GOLDEN
    async with running(llm_provider="simulated") as (c, _, _):
        body = (await c.get("/api/examples")).json()
    known = {g.question for g in GOLDEN}
    assert body["demo"] is True and len(body["questions"]) == 10 and len([q for q in body["questions"] if q in known]) == 8


async def test_examples_real_mode_is_not_demo() -> None:
    async with running() as (c, _, _):
        assert (await c.get("/api/examples")).json()["demo"] is False


async def test_benchmark_endpoint_serves_headline_and_404s_without_a_report(tmp_path) -> None:
    async with running(benchmark_report_path=str(tmp_path / "nope.json")) as (c, _, _):
        assert (await c.get("/api/benchmark")).status_code == 404
    report = tmp_path / "benchmark.json"
    report.write_text(json.dumps({"meta": {"llm": "x"}, "headline": {"accuracy": {"v1": {"k": 1}}}, "v1": ["big"]}))
    async with running(benchmark_report_path=str(report)) as (c, _, _):
        body = (await c.get("/api/benchmark")).json()
    assert body == {"meta": {"llm": "x"}, "headline": {"accuracy": {"v1": {"k": 1}}}, "source": "benchmark.json"}  # no per-case bulk


async def test_benchmark_falls_back_to_the_simulated_report(tmp_path) -> None:
    (tmp_path / "benchmark.simulated.json").write_text(json.dumps({"meta": {"simulated": True}, "headline": {"simulated": True}}))
    async with running(benchmark_report_path=str(tmp_path / "benchmark.json")) as (c, _, _):
        assert (await c.get("/api/benchmark")).json()["source"] == "benchmark.simulated.json"
