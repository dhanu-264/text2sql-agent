"""Fixed-window per-client rate limiter on Redis. Fails open: a Redis outage must not take the API down."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from redis.asyncio import Redis

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class RateLimiter:
    def __init__(self, redis: Redis | None, limit_per_minute: int, window_s: int = 60) -> None:
        self._r, self.limit, self._w = redis, limit_per_minute, window_s

    async def check(self, client: str) -> RateDecision:
        if self._r is None or self.limit <= 0:
            return RateDecision(True, self.limit, self.limit, 0)
        window = int(time.time() // self._w)
        key = f"t2s:rl:{client}:{window}"
        try:
            pipe = self._r.pipeline(transaction=True)
            pipe.incr(key)
            pipe.expire(key, self._w + 5)
            count = int((await pipe.execute())[0])
        except Exception as exc:  # noqa: BLE001
            log.warning("rate limiter unavailable; allowing request", extra={"ctx": {"error": type(exc).__name__}})
            return RateDecision(True, self.limit, self.limit, 0)
        return RateDecision(count <= self.limit, self.limit, max(0, self.limit - count),
                            0 if count <= self.limit else (window + 1) * self._w - int(time.time()) or 1)
