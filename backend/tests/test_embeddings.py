from __future__ import annotations

import json
import math

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.rag.embeddings import (EMBEDDING_DIM, GeminiEmbeddings, LocalHashEmbeddings, OpenAIEmbeddings,
                                get_embedder, l2_normalize, vector_literal)


def cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


async def test_local_is_deterministic_unit_length_768d() -> None:
    e = LocalHashEmbeddings()
    (a,), (b,) = await e.embed(["monthly revenue by plan"]), await e.embed(["monthly revenue by plan"])
    assert a == b and len(a) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in a)), 1.0, rel_tol=1e-9)


async def test_local_ranks_related_text_higher() -> None:
    e = LocalHashEmbeddings()
    q, tickets, invoices = await e.embed(["support ticket satisfaction score"]), await e.embed(
        ["TABLE support_tickets customer support tickets csat_score"]), await e.embed(["TABLE invoices billing amount_cents"])
    assert cos(q[0], tickets[0]) > cos(q[0], invoices[0])


async def test_openai_request_shape_and_index_ordering() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"], seen["body"] = request.headers["authorization"], json.loads(request.content)
        return httpx.Response(200, json={"data": [{"index": 1, "embedding": [0.0, 2.0]}, {"index": 0, "embedding": [3.0, 4.0]}]})

    out = await OpenAIEmbeddings("sk-test", transport=httpx.MockTransport(handler)).embed(["a", "b"])
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"] == {"model": "text-embedding-3-small", "input": ["a", "b"], "dimensions": 768}
    assert out == [[0.6, 0.8], [0.0, 1.0]]  # re-ordered by index and normalised


async def test_gemini_task_type_header_and_normalisation() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"], seen["body"] = request.headers["x-goog-api-key"], json.loads(request.content)
        return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]}]})

    out = await GeminiEmbeddings("g-key", transport=httpx.MockTransport(handler)).embed(["q"], kind="query")
    req = seen["body"]["requests"][0]
    assert seen["key"] == "g-key" and req["taskType"] == "RETRIEVAL_QUERY" and req["outputDimensionality"] == 768
    assert out == [[0.6, 0.8]]


async def test_retries_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(_: float) -> None: ...
    monkeypatch.setattr("app.core.http.asyncio.sleep", no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    out = await OpenAIEmbeddings("k", transport=httpx.MockTransport(handler)).embed(["x"])
    assert calls["n"] == 3 and out == [[1.0]]


def _settings(**kw: object) -> Settings:
    return Settings(migration_admin_password=SecretStr("a"), readonly_agent_password=SecretStr("b"), _env_file=None, **kw)  # type: ignore[arg-type]


def test_factory_selects_provider_and_requires_keys() -> None:
    assert isinstance(get_embedder(_settings()), LocalHashEmbeddings)
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        get_embedder(_settings(embedding_provider="openai"))
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        get_embedder(_settings(embedding_provider="gemini"))
    assert get_embedder(_settings(embedding_provider="gemini", gemini_api_key=SecretStr("k"))).model == "gemini-embedding-001"


def test_helpers() -> None:
    assert l2_normalize([0.0, 0.0]) == [0.0, 0.0]
    assert vector_literal([0.5, -1.0]) == "[0.5,-1]"
