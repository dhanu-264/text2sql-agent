"""Production wiring: pools + Redis + cache + retriever + LLM + sandbox + metrics -> AnalyticsAgent."""
from __future__ import annotations

import logging
from types import TracebackType
from typing import Any

from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis

import hashlib

from app.agent.chart import CHART_SYSTEM
from app.agent.graph import AgentDeps, AnalyticsAgent
from app.agent.prompts import SYSTEM_TEMPLATE
from app.cache.semantic_cache import SemanticCache
from app.core.config import Settings
from app.db.connection import create_async_pool
from app.llm.base import LLMProvider
from app.llm.providers import get_llm
from app.observability.metrics import Metrics
from app.rag.embeddings import EMBEDDING_DIM, get_embedder
from app.rag.retriever import SchemaRetriever
from app.sandbox.executor import SandboxExecutor
from app.sandbox.guardrail import SqlGuardrail

log = logging.getLogger(__name__)


def cache_fingerprint(llm_model: str, guardrail_max_rows: int) -> str:
    """Changes whenever the prompts, the LLM or the row cap change, so cached answers from an older
    configuration are never served (the embedding model is already part of each entry's tag)."""
    material = "\x00".join((SYSTEM_TEMPLATE, CHART_SYSTEM, llm_model, str(guardrail_max_rows)))
    return hashlib.sha256(material.encode()).hexdigest()[:8]


class AgentRuntime:
    def __init__(self, settings: Settings, llm: LLMProvider | None = None, metrics: Metrics | None = None) -> None:
        self.settings = settings
        self._llm = llm or get_llm(settings)
        self.metrics = metrics or Metrics()
        self._meta_pool: AsyncConnectionPool = create_async_pool(settings, "admin", max_size=3)  # agent_meta owner
        self._sandbox_pool: AsyncConnectionPool = create_async_pool(settings, "readonly", max_size=settings.sandbox_pool_size)
        self.redis: Redis | None = None
        self.cache: SemanticCache | None = None
        self.agent: AnalyticsAgent

    async def __aenter__(self) -> AgentRuntime:
        s = self.settings
        await self._meta_pool.open(wait=True)
        await self._sandbox_pool.open(wait=True)
        embedder = get_embedder(s)
        self.redis = Redis.from_url(s.redis_url)  # lazy: connects on first command, so a Redis outage never blocks start-up
        if s.cache_enabled:
            self.cache = SemanticCache(
                self.redis, threshold=s.cache_similarity_threshold, ttl_s=s.cache_ttl_seconds,
                max_entries=s.cache_max_entries,
                namespace=f"{s.cache_namespace}-{cache_fingerprint(self._llm.model, s.sandbox_max_rows)}",
                embedding_tag=f"{embedder.name}:{embedder.model}", dim=EMBEDDING_DIM)
        self.agent = AnalyticsAgent(AgentDeps(
            retriever=SchemaRetriever(self._meta_pool, embedder, s), llm=self._llm,
            guardrail=SqlGuardrail(max_rows=s.sandbox_max_rows),
            executor=SandboxExecutor(self._sandbox_pool, timeout_ms=s.sandbox_statement_timeout_ms, max_rows=s.sandbox_max_rows),
            settings=s, data_end=s.seed_end_date, cache=self.cache, embedder=embedder, on_result=self.metrics.observe))
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                        tb: TracebackType | None) -> None:
        if self.redis is not None:
            await self.redis.aclose()
        await self._sandbox_pool.close()
        await self._meta_pool.close()

    async def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {"postgres": False, "redis": None}
        try:
            async with self._meta_pool.connection() as conn:
                await conn.execute("SELECT 1")
            out["postgres"] = True
        except Exception:  # noqa: BLE001
            log.warning("postgres health check failed")
        if self.redis is not None:
            try:
                out["redis"] = bool(await self.redis.ping())
            except Exception:  # noqa: BLE001
                out["redis"] = False
        return out
