"""Schema + few-shot retriever (pgvector cosine search) used by the agent's retrieval node."""
from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Literal

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from app.core.config import Settings
from app.rag.embeddings import EmbeddingProvider, vector_literal


class RetrievedTable(BaseModel):
    name: str
    score: float | None  # cosine similarity; None for FK-expanded tables
    reason: Literal["semantic", "fk_expansion"]
    schema_text: str


class FewShotMatch(BaseModel):
    question: str
    sql: str
    difficulty: str
    score: float


class RetrievalResult(BaseModel):
    question: str
    tables: list[RetrievedTable]
    examples: list[FewShotMatch]
    timings_ms: dict[str, float]
    embedding_model: str

    def to_prompt_context(self) -> str:
        schema = "\n\n".join(t.schema_text for t in self.tables)
        shots = "\n\n".join(f"Q: {e.question}\nSQL:\n{e.sql}" for e in self.examples)
        return f"### Relevant schema (PostgreSQL)\n{schema}\n\n### Example queries\n{shots}"


def plan_expansion(semantic: Sequence[tuple[str, Sequence[str]]], max_tables: int) -> list[str]:
    """FK parents of the semantic hits, in hit order, needed so the LLM can join them. Capped at max_tables total."""
    chosen = {name for name, _ in semantic}
    extra: list[str] = []
    for _, parents in semantic:
        for parent in parents:
            if parent not in chosen and len(chosen) < max_tables:
                chosen.add(parent)
                extra.append(parent)
    return extra


class SchemaRetriever:
    def __init__(self, pool: AsyncConnectionPool, embedder: EmbeddingProvider, settings: Settings) -> None:
        self._pool, self._embedder, self._s = pool, embedder, settings

    async def retrieve(self, question: str, *, vector: Sequence[float] | None = None) -> RetrievalResult:
        t0 = time.perf_counter()
        vec = vector if vector is not None else (await self._embedder.embed([question], kind="query"))[0]
        literal = vector_literal(vec)
        t1 = time.perf_counter()

        async with self._pool.connection() as conn:
            hits = await (await conn.execute(
                """SELECT table_name, content, referenced_tables, 1 - (embedding <=> %s::vector) AS score
                   FROM agent_meta.schema_chunks ORDER BY embedding <=> %s::vector LIMIT %s""",
                (literal, literal, self._s.retrieval_top_tables))).fetchall()
            extra_names = plan_expansion([(h[0], h[2]) for h in hits], self._s.retrieval_max_tables)
            extras = []
            if extra_names:
                rows = await (await conn.execute(
                    "SELECT table_name, content FROM agent_meta.schema_chunks WHERE table_name = ANY(%s)",
                    (extra_names,))).fetchall()
                by_name = dict(rows)
                extras = [(n, by_name[n]) for n in extra_names if n in by_name]
            shots = await (await conn.execute(
                """SELECT question, sql, difficulty, 1 - (embedding <=> %s::vector) AS score
                   FROM agent_meta.few_shot_examples ORDER BY embedding <=> %s::vector LIMIT %s""",
                (literal, literal, self._s.retrieval_few_shot_k))).fetchall()
        t2 = time.perf_counter()

        tables = [RetrievedTable(name=h[0], score=float(h[3]), reason="semantic", schema_text=h[1]) for h in hits]
        tables += [RetrievedTable(name=n, score=None, reason="fk_expansion", schema_text=c) for n, c in extras]
        return RetrievalResult(
            question=question, tables=tables,
            examples=[FewShotMatch(question=q, sql=s, difficulty=d, score=float(sc)) for q, s, d, sc in shots],
            timings_ms={"embed": round((t1 - t0) * 1000, 2), "search": round((t2 - t1) * 1000, 2),
                        "total": round((t2 - t0) * 1000, 2)},
            embedding_model=f"{self._embedder.name}:{self._embedder.model}",
        )
