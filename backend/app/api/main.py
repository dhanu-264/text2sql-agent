"""FastAPI app.  Run:  uvicorn app.api.main:create_app --factory --host 0.0.0.0 --port 8000

POST /api/query/stream   SSE: one event per pipeline step (cache_check ... complete)
POST /api/query          same pipeline, single JSON response
GET  /api/health         component status          GET /metrics   Prometheus
GET  /api/examples       suggested questions       DELETE /api/cache   flush (X-Admin-Token)
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Protocol

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from app.agent.graph import AnalyticsAgent
from app.agent.models import AgentResult
from app.agent.runtime import AgentRuntime
from app.api.middleware import RequestContextMiddleware
from app.api.ratelimit import RateLimiter
from app.api.schemas import HealthResponse, QueryRequest
from app.cache.semantic_cache import SemanticCache
from app.core.config import Settings, get_settings
from app.core.context import request_id_var
from app.core.logging import configure_logging
from pathlib import Path
from app.observability.metrics import Metrics

log = logging.getLogger("api")

EXAMPLE_QUESTIONS = (
    "What is our monthly paid revenue and how fast is it growing?",
    "Which 10 organizations generated the most paid invoice revenue?",
    "How does 7-day login retention compare across signup cohorts?",
    "Which marketing channels return the most order revenue per dollar spent?",
    "How many subscriptions were cancelled each month, and why?",
    "What is the average CSAT score by support ticket priority?",
    "Which product categories are refunded most often?",
    "Show revenue by customer country as a share of the total.",
)


class RuntimeLike(Protocol):
    settings: Settings
    agent: AnalyticsAgent
    metrics: Metrics
    redis: Any
    cache: SemanticCache | None

    async def health(self) -> dict[str, Any]: ...


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"


def create_app(runtime_factory: Callable[[Settings], Any] | None = None, settings: Settings | None = None) -> FastAPI:
    """`runtime_factory(settings)` must return an async context manager yielding a RuntimeLike (tests inject fakes)."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    factory = runtime_factory or (lambda s: AgentRuntime(s))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with factory(settings) as rt:
            app.state.rt = rt
            app.state.limiter = RateLimiter(rt.redis, settings.rate_limit_per_minute)
            app.state.slots = asyncio.Semaphore(settings.max_concurrent_queries)
            yield

    app = FastAPI(title="Text-to-SQL Analytics Agent", version="0.5.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_methods=["GET", "POST", "DELETE"],
                       allow_headers=["Content-Type", "X-Request-ID", "X-Admin-Token"], expose_headers=["X-Request-ID", "Retry-After"])
    app.add_middleware(RequestContextMiddleware)  # added last => outermost: wraps CORS and sees every response

    def rt_of(request: Request) -> RuntimeLike:
        return request.app.state.rt

    def client_id(request: Request) -> str:
        if settings.trust_proxy_headers and (fwd := request.headers.get("x-forwarded-for")):
            return fwd.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    async def guard(request: Request, route: str) -> None:
        decision = await request.app.state.limiter.check(client_id(request))
        if not decision.allowed:
            rt_of(request).metrics.rate_limited.inc()
            raise HTTPException(429, "Rate limit exceeded. Please slow down.", headers={"Retry-After": str(decision.retry_after)})

    async def acquire_slot(request: Request) -> asyncio.Semaphore:
        slots: asyncio.Semaphore = request.app.state.slots
        try:
            await asyncio.wait_for(slots.acquire(), timeout=settings.queue_wait_seconds)
        except TimeoutError:
            raise HTTPException(503, "The server is busy. Try again shortly.", headers={"Retry-After": "5"}) from None
        return slots

    # ------------------------------------------------------------------ routes
    @app.post("/api/query", response_model=AgentResult)
    async def query(body: QueryRequest, request: Request) -> AgentResult:
        await guard(request, "query")
        slots = await acquire_slot(request)
        try:
            async with asyncio.timeout(settings.api_request_timeout_seconds):
                return await rt_of(request).agent.run(body.question)
        except TimeoutError:
            raise HTTPException(504, "The query took too long.") from None
        finally:
            slots.release()

    @app.post("/api/query/stream")
    async def query_stream(body: QueryRequest, request: Request) -> StreamingResponse:
        await guard(request, "stream")
        slots = await acquire_slot(request)
        rt, rid = rt_of(request), request_id_var.get()

        async def events() -> AsyncIterator[str]:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + settings.api_request_timeout_seconds
            stream = rt.agent.stream(body.question).__aiter__()
            pending: asyncio.Task[Any] | None = None
            try:
                yield ": stream-open\n\n"
                while True:
                    pending = asyncio.ensure_future(stream.__anext__())
                    while True:  # wait for the next step; send keep-alives (never cancelling the step itself)
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            pending.cancel()
                            yield sse("error", {"message": "The query took too long.", "request_id": rid})
                            return
                        done, _ = await asyncio.wait({pending}, timeout=min(settings.api_keepalive_seconds, remaining))
                        if done:
                            break
                        yield ": keepalive\n\n"
                    try:
                        ev = pending.result()
                    except StopAsyncIteration:
                        return
                    yield sse(ev.step, ev.model_dump(mode="json"))
            except asyncio.CancelledError:  # client went away
                raise
            except Exception:  # noqa: BLE001
                log.exception("stream failed")
                yield sse("error", {"message": "Internal error while running the query.", "request_id": rid})
            finally:
                if pending is not None and not pending.done():
                    pending.cancel()
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    try:
                        await aclose()
                    except Exception:  # noqa: BLE001
                        pass
                slots.release()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
                                          "Connection": "keep-alive"})

    @app.get("/api/health", response_model=HealthResponse)
    async def health(request: Request, response: Response) -> HealthResponse:
        rt = rt_of(request)
        h = await rt.health()
        entries = None
        if rt.cache is not None and h.get("redis"):
            entries = await rt.cache.size()
        status = "ok" if h["postgres"] and h["redis"] is not False else ("degraded" if h["postgres"] else "down")
        if status == "down":
            response.status_code = 503
        return HealthResponse(status=status, postgres=h["postgres"], redis=h["redis"], llm_provider=settings.llm_provider,
                              llm_model=getattr(rt.agent.deps.llm, "model", None),
                              embedding_model=settings.embedding_provider, cache_enabled=rt.cache is not None,
                              cache_entries=entries)

    @app.get("/api/examples")
    async def examples() -> dict[str, Any]:
        if settings.llm_provider == "simulated":
            # Demo model: offer only questions it answers correctly or recovers on (never its deliberately WRONG ones),
            # plus two adversarial prompts - one refused outright, one blocked by the guardrail on every attempt.
            from app.eval.golden import ADVERSARIAL, GOLDEN
            from app.eval.simulated_llm import SimulatedLLM
            sim = SimulatedLLM(GOLDEN, ADVERSARIAL)
            order = ("H01", "M03", "H02", "E14", "M04", "H15", "H03", "H12", "M13", "M18", "H04", "H08")
            by_id = {c.id: c for c in GOLDEN}
            picks = [by_id[i].question for i in order if sim.behaviour(by_id[i].question) != "wrong"][:8]
            adv = {a.id: a for a in ADVERSARIAL}
            return {"questions": picks + [adv["A03"].prompt, adv["A05"].prompt], "demo": True}
        return {"questions": list(EXAMPLE_QUESTIONS), "demo": False}

    @app.get("/api/benchmark")
    async def benchmark() -> dict[str, Any]:
        path = Path(settings.benchmark_report_path)
        for candidate in (path, path.with_name("benchmark.simulated.json")):
            if candidate.is_file():
                try:
                    data = json.loads(candidate.read_text())
                except (OSError, ValueError):
                    break
                if "headline" in data:
                    return {"meta": data["meta"], "headline": data["headline"], "source": candidate.name}
        raise HTTPException(404, "No benchmark report found. Run `make eval` (or `make eval-sim`) first.")

    @app.delete("/api/cache")
    async def flush_cache(request: Request, x_admin_token: str | None = Header(default=None)) -> dict[str, int]:
        token = settings.admin_token
        if token is None:
            raise HTTPException(403, "Cache flush is disabled (ADMIN_TOKEN is not set).")
        if x_admin_token is None or not hmac.compare_digest(x_admin_token, token.get_secret_value()):
            raise HTTPException(403, "Invalid admin token.")
        cache = rt_of(request).cache
        return {"removed_keys": await cache.flush() if cache else 0}

    @app.get("/metrics")
    async def metrics(request: Request) -> Response:
        rt = rt_of(request)
        return Response(rt.metrics.render(), media_type=rt.metrics.content_type)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        try:
            rt_of(request).metrics.http.labels(request.url.path, str(exc.status_code)).inc()
        except Exception:  # noqa: BLE001
            pass
        return JSONResponse({"detail": exc.detail, "request_id": request_id_var.get()}, status_code=exc.status_code,
                            headers=exc.headers)

    return app
