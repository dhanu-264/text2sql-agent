"""Prometheus metrics. One Metrics instance per app (own registry), fed from AgentResult via `observe`."""
from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest

from app.agent.models import AgentResult

_LAT = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80)


class Metrics:
    content_type = CONTENT_TYPE_LATEST

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry or CollectorRegistry()
        r = self.registry
        self.queries = Counter("t2s_queries_total", "Completed queries", ["status", "cache"], registry=r)
        self.latency = Histogram("t2s_query_latency_seconds", "End-to-end agent latency", ["cache"], buckets=_LAT, registry=r)
        self.step_latency = Histogram("t2s_step_latency_seconds", "Per pipeline step latency", ["step"], buckets=_LAT, registry=r)
        self.tokens = Counter("t2s_llm_tokens_total", "LLM tokens", ["direction", "purpose"], registry=r)
        self.cost = Counter("t2s_llm_cost_usd_total", "Estimated LLM spend (needs LLM_PRICE_* settings)", registry=r)
        self.retries = Counter("t2s_agent_retries_total", "Self-correction retries", registry=r)
        self.attempts = Counter("t2s_sql_attempts_total", "SQL attempts by outcome stage", ["stage"], registry=r)
        self.blocks = Counter("t2s_guardrail_violations_total", "Guardrail violations by code", ["code"], registry=r)
        self.http = Counter("t2s_http_requests_total", "HTTP requests", ["route", "status"], registry=r)
        self.rate_limited = Counter("t2s_rate_limited_total", "Requests rejected by the rate limiter", registry=r)

    def observe(self, result: AgentResult) -> None:
        cached = bool(result.cache and result.cache.hit)
        label = "hit" if cached else "miss"
        self.queries.labels(result.status, label).inc()
        total_ms = result.timings_ms.get("total")
        if total_ms is not None:
            self.latency.labels(label).observe(total_ms / 1000)
        for step, ms in result.timings_ms.items():
            if step != "total":
                self.step_latency.labels(step).observe(ms / 1000)
        for call in result.llm_calls:
            self.tokens.labels("input", call.purpose).inc(call.usage.input_tokens)
            self.tokens.labels("output", call.purpose).inc(call.usage.output_tokens)
        if result.estimated_cost_usd:
            self.cost.inc(result.estimated_cost_usd)
        if not cached:
            self.retries.inc(result.retries)
            for att in result.attempts:
                self.attempts.labels(att.stage).inc()
                for code in att.violations:
                    self.blocks.labels(code).inc()

    def render(self) -> bytes:
        return generate_latest(self.registry)
