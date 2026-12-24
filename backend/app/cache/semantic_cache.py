"""Redis semantic query cache (cosine similarity on question embeddings).

Layout (all keys prefixed t2s:<namespace>:):
    entry:<id>    HASH  question, norm, model, embedding(float32 bytes), payload(JSON), created, hits
    index         ZSET  id scored by creation time (bounded to max_entries; oldest evicted)
    exact:<sha>   STRING normalised-question hash -> id     (O(1) path that skips the vector scan)

Lookup = exact path, else brute-force cosine over the <= max_entries newest embeddings (numpy matmul).
This works on plain `redis:7`; with RediSearch/redis-stack the scan would become a KNN query.

A semantic hit also has to pass cheap "guards" (same numbers, same negations, same polarity) because
embeddings tend to score "top 5" vs "top 10" or "churned" vs "did not churn" very close together.
Every Redis failure is swallowed (logged) and treated as a miss: the cache must never break a query.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import numpy as np
from redis.asyncio import Redis

log = logging.getLogger(__name__)

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_WORD_NUMBERS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
                 "eight": "8", "nine": "9", "ten": "10", "twelve": "12", "twenty": "20", "fifty": "50", "hundred": "100"}
_NEGATIONS = frozenset({"not", "no", "never", "without", "except", "excluding", "exclude", "non", "isnt", "arent", "didnt"})
_LOW_POLARITY = frozenset({"lowest", "bottom", "least", "worst", "fewest", "smallest", "decrease", "decreased",
                           "decline", "declined", "declining", "drop", "dropped", "fall", "fell", "worse"})


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question.lower()).strip(" \t\n?.!")


def _tokens(question: str) -> list[str]:
    return re.findall(r"[a-z0-9.']+", question.lower().replace("'", ""))


def guard_signature(question: str) -> tuple[tuple[str, ...], frozenset[str], bool]:
    """(sorted numbers, negation words, 'asks for the low end') - must match for a semantic hit."""
    toks = _tokens(question)
    numbers = sorted(_WORD_NUMBERS.get(t, t) for t in toks if t in _WORD_NUMBERS or _NUMBER.fullmatch(t))
    return tuple(numbers), frozenset(t for t in toks if t in _NEGATIONS), any(t in _LOW_POLARITY for t in toks)


@dataclass(frozen=True)
class CacheHit:
    payload: dict[str, Any]
    score: float
    matched_question: str
    age_seconds: float
    exact: bool


@dataclass(frozen=True)
class LookupResult:
    hit: CacheHit | None
    best_score: float | None = None        # closest candidate even when below threshold (telemetry / UI hint)
    best_question: str | None = None


def _vec(values: list[float] | np.ndarray) -> np.ndarray:
    v = np.asarray(values, dtype=np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n else v


class SemanticCache:
    def __init__(self, redis: Redis, *, threshold: float = 0.95, ttl_s: int = 86_400, max_entries: int = 500,
                 namespace: str = "v1", embedding_tag: str = "unknown", dim: int = 768) -> None:
        self._r, self.threshold, self._ttl, self._max = redis, threshold, ttl_s, max_entries
        self._tag, self._dim, self._p = embedding_tag, dim, f"t2s:{namespace}:"

    # ------------------------------------------------------------------ keys
    def _entry(self, id_: str) -> str:
        return f"{self._p}entry:{id_}"

    @property
    def _index(self) -> str:
        return f"{self._p}index"

    def _exact(self, question: str) -> str:
        return f"{self._p}exact:{hashlib.sha256(normalize(question).encode()).hexdigest()[:32]}"

    # ------------------------------------------------------------------ lookup
    async def lookup(self, question: str, vector: list[float]) -> LookupResult:
        try:
            return await self._lookup(question, vector)
        except Exception as exc:  # noqa: BLE001 - fail open
            log.warning("cache lookup failed; treating as miss", extra={"ctx": {"error": type(exc).__name__}})
            return LookupResult(None)

    async def _lookup(self, question: str, vector: list[float]) -> LookupResult:
        raw_id = await self._r.get(self._exact(question))
        if raw_id is not None:
            hit = await self._load(raw_id.decode(), 1.0, exact=True)
            if hit is not None:
                return LookupResult(hit, 1.0, hit.matched_question)

        ids = [i.decode() for i in await self._r.zrevrange(self._index, 0, self._max - 1)]
        if not ids:
            return LookupResult(None)
        pipe = self._r.pipeline(transaction=False)
        for i in ids:
            pipe.hmget(self._entry(i), "embedding", "model", "question")
        rows = await pipe.execute()

        live: list[tuple[str, bytes, str]] = []
        dead: list[str] = []
        for id_, (emb, model, q) in zip(ids, rows):
            if emb is None:
                dead.append(id_)                    # entry expired but still indexed
            elif model is not None and model.decode() == self._tag and len(emb) == self._dim * 4:
                live.append((id_, emb, q.decode()))  # other embedding models / dims are incomparable: skipped
        if dead:
            await self._r.zrem(self._index, *dead)
        if not live:
            return LookupResult(None)

        matrix = np.vstack([np.frombuffer(e, dtype=np.float32) for _, e, _ in live])
        scores = matrix @ _vec(vector)
        order = np.argsort(-scores)
        best = int(order[0])
        result_kwargs = {"best_score": float(scores[best]), "best_question": live[best][2]}
        wanted = guard_signature(question)
        for idx in order:
            score = float(scores[idx])
            if score < self.threshold:
                break
            id_, _, matched_q = live[int(idx)]
            if guard_signature(matched_q) != wanted:
                continue
            hit = await self._load(id_, score, exact=False)
            if hit is not None:
                return LookupResult(hit, **result_kwargs)
        return LookupResult(None, **result_kwargs)

    async def _load(self, id_: str, score: float, *, exact: bool) -> CacheHit | None:
        payload, question, created = await self._r.hmget(self._entry(id_), "payload", "question", "created")
        if payload is None:
            return None
        await self._r.hincrby(self._entry(id_), "hits", 1)
        return CacheHit(json.loads(payload), score, question.decode(), max(0.0, time.time() - float(created)), exact)

    # ------------------------------------------------------------------ write
    async def store(self, question: str, vector: list[float], payload: dict[str, Any]) -> bool:
        try:
            exact_key = self._exact(question)
            if await self._r.exists(exact_key):
                return False  # identical question already cached
            id_ = uuid.uuid4().hex[:16]
            now = time.time()
            pipe = self._r.pipeline(transaction=True)
            pipe.hset(self._entry(id_), mapping={
                "question": question, "model": self._tag, "embedding": _vec(vector).tobytes(),
                "payload": json.dumps(payload, separators=(",", ":"), default=str), "created": now, "hits": 0})
            pipe.expire(self._entry(id_), self._ttl)
            pipe.set(exact_key, id_, ex=self._ttl)
            pipe.zadd(self._index, {id_: now})
            await pipe.execute()
            await self._evict()
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("cache store failed", extra={"ctx": {"error": type(exc).__name__}})
            return False

    async def _evict(self) -> None:
        excess = await self._r.zcard(self._index) - self._max
        if excess > 0:
            old = [i.decode() for i in await self._r.zrange(self._index, 0, excess - 1)]
            pipe = self._r.pipeline(transaction=False)
            for i in old:
                pipe.hget(self._entry(i), "question")
            for q in await pipe.execute():
                if q is not None:
                    await self._r.delete(self._exact(q.decode()))
            await self._r.delete(*[self._entry(i) for i in old])
            await self._r.zrem(self._index, *old)

    # ------------------------------------------------------------------ admin
    async def size(self) -> int:
        return int(await self._r.zcard(self._index))

    async def flush(self) -> int:
        """Delete every key of this namespace. Returns the number of keys removed."""
        removed = 0
        async for key in self._r.scan_iter(match=f"{self._p}*", count=500):
            removed += await self._r.delete(key)
        return removed

    async def ping(self) -> bool:
        try:
            return bool(await self._r.ping())
        except Exception:  # noqa: BLE001
            return False
