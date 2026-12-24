from __future__ import annotations

import math

import fakeredis.aioredis
import numpy as np
import pytest

from app.cache.semantic_cache import SemanticCache, guard_signature, normalize

DIM = 768


def unit(i: int) -> list[float]:
    v = np.zeros(DIM, dtype=np.float32)
    v[i] = 1.0
    return v.tolist()


def at_cosine(base: int, other: int, cos: float) -> list[float]:
    """Unit vector whose cosine similarity with unit(base) is exactly `cos`."""
    v = np.zeros(DIM, dtype=np.float32)
    v[base], v[other] = cos, math.sqrt(1 - cos * cos)
    return v.tolist()


@pytest.fixture
def redis():
    return fakeredis.aioredis.FakeRedis()


def make(redis, **kw) -> SemanticCache:
    return SemanticCache(redis, threshold=0.95, ttl_s=3600, max_entries=kw.pop("max_entries", 50),
                         namespace=kw.pop("namespace", "t"), embedding_tag=kw.pop("tag", "m1"), **kw)


async def test_empty_cache_misses() -> None:
    res = await make(fakeredis.aioredis.FakeRedis()).lookup("anything", unit(0))
    assert res.hit is None and res.best_score is None


async def test_exact_repeat_hits_without_vector_scan(redis) -> None:
    cache = make(redis)
    assert await cache.store("Monthly revenue?", unit(0), {"sql": "SELECT 1"})
    res = await cache.lookup("  monthly   REVENUE ", unit(5))      # different vector: exact path ignores it
    assert res.hit is not None and res.hit.exact and res.hit.score == 1.0 and res.hit.payload == {"sql": "SELECT 1"}
    assert res.hit.matched_question == "Monthly revenue?" and res.hit.age_seconds >= 0


@pytest.mark.parametrize(("cosine", "expect_hit"), [(0.9501, True), (0.99, True), (0.9499, False), (0.80, False)])
async def test_threshold_boundary(redis, cosine: float, expect_hit: bool) -> None:
    cache = make(redis)
    await cache.store("revenue by month", unit(0), {"n": 1})
    res = await cache.lookup("how much did we earn per month", at_cosine(0, 1, cosine))
    assert (res.hit is not None) is expect_hit
    assert res.best_score == pytest.approx(cosine, abs=1e-4) and res.best_question == "revenue by month"
    if res.hit:
        assert not res.hit.exact and res.hit.score == pytest.approx(cosine, abs=1e-4)


async def test_picks_the_best_of_several_candidates(redis) -> None:
    cache = make(redis)
    await cache.store("q far", at_cosine(0, 1, 0.5), {"which": "far"})
    await cache.store("q near", at_cosine(0, 2, 0.97), {"which": "near"})
    await cache.store("q other", unit(3), {"which": "other"})
    res = await cache.lookup("a paraphrase", unit(0))
    assert res.hit is not None and res.hit.payload == {"which": "near"}


@pytest.mark.parametrize(("stored", "asked"), [
    ("top 5 countries by revenue", "top 10 countries by revenue"),
    ("top five countries by revenue", "top 10 countries by revenue"),
    ("customers who churned", "customers who did not churn"),
    ("users without orders", "users with orders"),
    ("which plan has the highest revenue", "which plan has the lowest revenue"),
    ("best selling products", "worst selling products"),
])
async def test_guards_reject_near_identical_but_different_questions(redis, stored: str, asked: str) -> None:
    cache = make(redis)
    await cache.store(stored, unit(0), {"x": 1})
    res = await cache.lookup(asked, at_cosine(0, 1, 0.99))   # embedding says "same", guards say "different"
    assert res.hit is None and res.best_score == pytest.approx(0.99, abs=1e-4)


async def test_guards_allow_true_paraphrases(redis) -> None:
    cache = make(redis)
    await cache.store("top five countries by revenue", unit(0), {"x": 1})
    assert (await cache.lookup("show the top 5 countries ranked by revenue", at_cosine(0, 1, 0.97))).hit is not None


def test_guard_signature_and_normalize() -> None:
    assert guard_signature("Top FIVE in 2026") == (("2026", "5"), frozenset(), False)
    assert guard_signature("users that didn't buy")[1] == frozenset({"didnt"})
    assert guard_signature("lowest churn")[2] is True
    assert normalize("  What's   the  revenue?? ") == "what's the revenue"


async def test_other_embedding_models_and_dims_are_ignored(redis) -> None:
    await make(redis, tag="old-model").store("revenue by month", unit(0), {"x": 1})
    assert (await make(redis, tag="new-model").lookup("income per month", unit(0))).hit is None
    short = make(redis, tag="m1")
    await short.store("short vec", unit(0)[:10] + [0.0] * 0, {"x": 1})   # wrong dimension stored
    assert (await make(redis).lookup("something else", unit(0))).hit is None


async def test_duplicate_store_is_a_noop(redis) -> None:
    cache = make(redis)
    assert await cache.store("same q", unit(0), {"v": 1}) is True
    assert await cache.store("Same Q?", unit(0), {"v": 2}) is False
    assert await cache.size() == 1
    assert (await cache.lookup("same q", unit(0))).hit.payload == {"v": 1}


async def test_ttl_is_set_and_expired_entries_are_cleaned_from_index(redis) -> None:
    cache = make(redis)
    await cache.store("will expire", unit(0), {"x": 1})
    (entry_key,) = [k async for k in redis.scan_iter(match="t2s:t:entry:*")]
    assert 0 < await redis.ttl(entry_key) <= 3600
    await redis.delete(entry_key)                                   # simulate TTL expiry
    assert (await cache.lookup("another question", unit(0))).hit is None
    assert await cache.size() == 0                                  # dangling index id was removed


async def test_eviction_keeps_newest_max_entries_and_drops_exact_keys(redis) -> None:
    cache = make(redis, max_entries=3)
    for i in range(5):
        await cache.store(f"question number {i}", unit(i), {"i": i})
    assert await cache.size() == 3
    assert (await cache.lookup("question number 0", unit(100))).hit is None       # evicted, exact key gone too
    assert (await cache.lookup("question number 4", unit(100))).hit.payload == {"i": 4}


async def test_hit_counter_and_flush_scoped_to_namespace(redis) -> None:
    a, b = make(redis, namespace="a"), make(redis, namespace="b")
    await a.store("q one", unit(0), {"x": 1})
    await b.store("q one", unit(0), {"x": 2})
    await a.lookup("q one", unit(0))
    (key,) = [k async for k in redis.scan_iter(match="t2s:a:entry:*")]
    assert await redis.hget(key, "hits") == b"1"
    assert await a.flush() > 0
    assert await a.size() == 0 and await b.size() == 1
    assert (await b.lookup("q one", unit(0))).hit.payload == {"x": 2}


class BrokenRedis:
    def __getattr__(self, name):
        async def boom(*a, **k):
            raise ConnectionError("redis down")
        return boom

    def pipeline(self, *a, **k):
        raise ConnectionError("redis down")


async def test_redis_failures_fail_open() -> None:
    cache = SemanticCache(BrokenRedis(), embedding_tag="m1")  # type: ignore[arg-type]
    assert (await cache.lookup("q", unit(0))).hit is None
    assert await cache.store("q", unit(0), {"x": 1}) is False
    assert await cache.ping() is False
