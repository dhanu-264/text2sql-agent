"""Real Redis + real Postgres + a real uvicorn socket. Skipped automatically when any dependency is missing."""
from __future__ import annotations

import asyncio
import json
import socket
import time
import uuid

import httpx
import psycopg
import pytest
import redis as redis_sync
import uvicorn
from pydantic import ValidationError

from app.agent.runtime import AgentRuntime
from app.api.main import create_app
from app.cache.semantic_cache import SemanticCache
from app.core.config import Settings
from app.llm.fake import FakeLLM
from tests.test_semantic_cache import at_cosine, unit

pytestmark = pytest.mark.integration

SQL_REVENUE = ("SELECT date_trunc('month', issued_at)::date AS month, SUM(amount_cents)/100.0 AS revenue_usd "
               "FROM invoices WHERE status = 'paid' GROUP BY 1 ORDER BY 1")
CHART = '{"chart_type":"line","title":"Monthly paid revenue","x_key":"month","y_keys":["revenue_usd"],"insight":"Revenue grows through the year."}'


@pytest.fixture(scope="module")
def settings() -> Settings:
    try:
        s = Settings()  # type: ignore[call-arg]
        with psycopg.connect(**s.conninfo("admin")) as conn:
            if conn.execute("SELECT to_regclass('agent_meta.schema_chunks')").fetchone()[0] is None:
                pytest.skip("run `python -m app.rag.ingest` first")
        redis_sync.Redis.from_url(s.redis_url).ping()
    except (ValidationError, psycopg.OperationalError, redis_sync.RedisError) as exc:
        pytest.skip(f"stack not available: {exc}")
    return s.model_copy(update={"cache_namespace": f"it-{uuid.uuid4().hex[:8]}", "rate_limit_per_minute": 0,
                                "embedding_provider": "local"})


@pytest.fixture(autouse=True)
def _cleanup(settings: Settings):
    yield
    r = redis_sync.Redis.from_url(settings.redis_url)
    for key in r.scan_iter(match=f"t2s:{settings.cache_namespace}*"):
        r.delete(key)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class SlowFake(FakeLLM):
    async def complete(self, *a, **k):
        await asyncio.sleep(0.4)
        return await super().complete(*a, **k)


async def serve(settings: Settings, llm):
    app = create_app(lambda s: AgentRuntime(s, llm), settings)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started, "uvicorn did not start"
    return server, task, f"http://127.0.0.1:{port}"


async def test_sse_events_arrive_incrementally_over_a_real_socket(settings: Settings) -> None:
    llm = SlowFake([f"```sql\n{SQL_REVENUE}\n```", CHART], repeat_last=True)
    server, task, base = await serve(settings, llm)
    try:
        arrivals: list[tuple[float, str, str]] = []
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=30) as client:
            async with client.stream("POST", f"{base}/api/query/stream", json={"question": "Monthly paid revenue"}) as r:
                assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
                event = None
                async for line in r.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        d = json.loads(line[6:])
                        arrivals.append((time.perf_counter() - t0, event, d["status"]))
        done = [(round(t, 2), n) for t, n, st in arrivals if st != "started"]
        names = [n for _, n in done]
        assert names == ["cache_check", "schema_retrieval", "sql_generation", "ast_validation", "sql_execution", "chart_spec", "complete"]
        times = dict((n, t) for t, n in done)
        assert times["sql_generation"] > 0.35 and times["chart_spec"] - times["sql_execution"] > 0.35   # LLM latency is visible...
        assert times["schema_retrieval"] < 0.35 < times["sql_generation"]   # ...and earlier steps were delivered BEFORE the LLM finished
        assert times["complete"] > 0.75
    finally:
        server.should_exit = True
        await task


async def test_cache_hit_over_http_is_much_faster_and_free(settings: Settings) -> None:
    llm = SlowFake([f"```sql\n{SQL_REVENUE}\n```", CHART], repeat_last=True)
    server, task, base = await serve(settings, llm)
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            t = time.perf_counter()
            miss = (await client.post(f"{base}/api/query", json={"question": "Monthly paid revenue"})).json()
            miss_ms = (time.perf_counter() - t) * 1000
            t = time.perf_counter()
            hit = (await client.post(f"{base}/api/query", json={"question": "monthly paid revenue?"})).json()  # normalised repeat
            hit_ms = (time.perf_counter() - t) * 1000
            health = (await client.get(f"{base}/api/health")).json()
            metrics = (await client.get(f"{base}/metrics")).text
        print(f"\n[latency] miss={miss_ms:.0f}ms hit={hit_ms:.0f}ms")
        assert miss["status"] == "success" and miss["row_count"] == 12 and miss["cache"]["hit"] is False
        assert hit["cache"]["hit"] and hit["cache"]["exact"] and hit["rows"] == miss["rows"] and hit["usage"]["input_tokens"] == 0
        assert hit_ms < miss_ms / 5 and hit["timings_ms"]["total"] < 100
        assert health["status"] == "ok" and health["redis"] is True and health["cache_entries"] == 1
        assert 't2s_queries_total{cache="hit",status="success"} 1.0' in metrics
        assert len(llm.calls) == 2   # only the first request touched the LLM
    finally:
        server.should_exit = True
        await task


async def test_real_redis_semantic_cache_threshold_guards_ttl_and_eviction(settings: Settings) -> None:
    from redis.asyncio import Redis
    r = Redis.from_url(settings.redis_url)
    try:
        cache = SemanticCache(r, threshold=0.95, ttl_s=120, max_entries=3, namespace=settings.cache_namespace, embedding_tag="m")
        await cache.store("top 5 countries by revenue", unit(0), {"v": 1})

        paraphrase = await cache.lookup("income by nation, five best", at_cosine(0, 1, 0.97))
        assert paraphrase.hit is not None and not paraphrase.hit.exact and paraphrase.hit.payload == {"v": 1}
        assert (await cache.lookup("income by nation, five best", at_cosine(0, 1, 0.90))).hit is None
        wrong_number = await cache.lookup("top 10 countries by revenue", at_cosine(0, 1, 0.99))
        assert wrong_number.hit is None and wrong_number.best_score == pytest.approx(0.99, abs=1e-4)   # guard, not threshold

        keys = [k async for k in r.scan_iter(match=f"t2s:{settings.cache_namespace}:entry:*")]
        assert len(keys) == 1 and 0 < await r.ttl(keys[0]) <= 120

        for i in range(1, 5):
            await cache.store(f"unrelated question {i}", unit(i), {"i": i})
        assert await cache.size() == 3                                          # bounded
        assert (await cache.lookup("top 5 countries by revenue", unit(200))).hit is None   # oldest evicted
        assert (await cache.lookup("unrelated question 4", unit(200))).hit.payload == {"i": 4}
        assert await cache.flush() > 0 and await cache.size() == 0
    finally:
        await r.aclose()
