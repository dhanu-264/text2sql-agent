"""Embedding provider abstraction: local (offline), OpenAI, Gemini. All emit 768-d L2-normalised vectors."""
from __future__ import annotations

import hashlib
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any, Literal

import httpx

from app.core.config import Settings
from app.core.http import post_json as _post_json

EMBEDDING_DIM = 768  # must match vector(768) in migrations/001_agent_meta.sql
Kind = Literal["document", "query"]


def l2_normalize(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    return [float(x) for x in vec] if norm == 0 else [x / norm for x in vec]


def vector_literal(vec: Sequence[float]) -> str:
    """pgvector text literal, e.g. '[0.1,0.2]' (use with %s::vector)."""
    return "[" + ",".join(f"{x:.7g}" for x in vec) + "]"


class EmbeddingProvider(ABC):
    name: str
    model: str

    @abstractmethod
    async def embed(self, texts: Sequence[str], kind: Kind = "document") -> list[list[float]]: ...


class LocalHashEmbeddings(EmbeddingProvider):
    """Deterministic signed feature-hashing over word unigrams + bigrams.

    Lexical, not semantic - but offline, free and reproducible, which is what CI and the eval
    harness need. Use `openai` / `gemini` for real semantic retrieval.
    """

    name = "local"
    model = "hash-v1"
    _token = re.compile(r"[a-z0-9]+")

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self.dim = dim

    @staticmethod
    def _stem(tok: str) -> str:
        return tok[:-1] if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss") else tok

    def _vector(self, text: str) -> list[float]:
        toks = [self._stem(t) for t in self._token.findall(text.lower())]
        feats = [(t, 1.0) for t in toks] + [(f"{a}_{b}", 0.5) for a, b in zip(toks, toks[1:])]
        vec = [0.0] * self.dim
        for feat, weight in feats:
            digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dim
            vec[idx] += weight if digest[4] & 1 else -weight
        return l2_normalize(vec)

    async def embed(self, texts: Sequence[str], kind: Kind = "document") -> list[list[float]]:
        return [self._vector(t) for t in texts]


class OpenAIEmbeddings(EmbeddingProvider):
    name = "openai"
    BATCH = 64

    def __init__(self, api_key: str, model: str = "text-embedding-3-small",
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.model, self._key, self._transport = model, api_key, transport

    async def embed(self, texts: Sequence[str], kind: Kind = "document") -> list[list[float]]:
        out: list[list[float]] = []
        async with httpx.AsyncClient(timeout=30, transport=self._transport) as client:
            for i in range(0, len(texts), self.BATCH):
                data = await _post_json(
                    client, "https://api.openai.com/v1/embeddings", {"Authorization": f"Bearer {self._key}"},
                    {"model": self.model, "input": list(texts[i:i + self.BATCH]), "dimensions": EMBEDDING_DIM},
                )
                rows = sorted(data["data"], key=lambda d: d["index"])
                out.extend(l2_normalize(r["embedding"]) for r in rows)
        return out


class GeminiEmbeddings(EmbeddingProvider):
    name = "gemini"
    BATCH = 100

    def __init__(self, api_key: str, model: str = "gemini-embedding-001",
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.model, self._key, self._transport = model, api_key, transport

    async def embed(self, texts: Sequence[str], kind: Kind = "document") -> list[list[float]]:
        task = "RETRIEVAL_QUERY" if kind == "query" else "RETRIEVAL_DOCUMENT"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:batchEmbedContents"
        out: list[list[float]] = []
        async with httpx.AsyncClient(timeout=30, transport=self._transport) as client:
            for i in range(0, len(texts), self.BATCH):
                requests = [
                    {"model": f"models/{self.model}", "content": {"parts": [{"text": t}]},
                     "taskType": task, "outputDimensionality": EMBEDDING_DIM}
                    for t in texts[i:i + self.BATCH]
                ]
                data = await _post_json(client, url, {"x-goog-api-key": self._key}, {"requests": requests})
                out.extend(l2_normalize(e["values"]) for e in data["embeddings"])  # truncated dims need re-normalising
        return out


def get_embedder(settings: Settings) -> EmbeddingProvider:
    provider = settings.embedding_provider
    if provider == "local":
        return LocalHashEmbeddings()
    if provider == "openai":
        if settings.openai_api_key is None:
            raise ValueError("EMBEDDING_PROVIDER=openai requires OPENAI_API_KEY")
        return OpenAIEmbeddings(settings.openai_api_key.get_secret_value(), settings.embedding_model or "text-embedding-3-small")
    if settings.gemini_api_key is None:
        raise ValueError("EMBEDDING_PROVIDER=gemini requires GEMINI_API_KEY")
    return GeminiEmbeddings(settings.gemini_api_key.get_secret_value(), settings.embedding_model or "gemini-embedding-001")
