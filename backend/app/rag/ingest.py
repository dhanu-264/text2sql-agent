"""Ingest schema metadata + few-shot exemplars into pgvector.

    python -m app.rag.ingest [--skip-validate] [--force]

Idempotent: rows whose content hash (provider + model + text) is unchanged are not re-embedded.
Every few-shot SQL is executed against the real data as readonly_agent before it is stored.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import time
from pathlib import Path

import psycopg

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.connection import connect
from app.rag.embeddings import EmbeddingProvider, get_embedder, vector_literal
from app.rag.few_shot import FEW_SHOT_SEEDS
from app.rag.introspect import TableInfo, introspect

log = logging.getLogger("ingest")
MIGRATIONS = Path(__file__).parent / "migrations"


def apply_migrations(conn: psycopg.Connection) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        conn.execute(path.read_text())  # type: ignore[arg-type]
        log.info("migration applied", extra={"ctx": {"file": path.name}})


def _hash(embedder: EmbeddingProvider, text: str) -> str:
    return hashlib.sha256(f"{embedder.name}:{embedder.model}:{text}".encode()).hexdigest()


def validate_few_shots(settings: Settings) -> None:
    """Execute every exemplar as the sandbox role; raises on the first broken one."""
    with connect(settings, "readonly", autocommit=True) as conn:
        for seed in FEW_SHOT_SEEDS:
            try:
                n = conn.execute(f"SELECT count(*) FROM ({seed.sql}) AS q").fetchone()  # type: ignore[arg-type]
            except psycopg.Error as exc:
                raise RuntimeError(f"few-shot example failed: {seed.question!r}: {exc}") from exc
            log.info("few-shot validated", extra={"ctx": {"question": seed.question, "rows": n[0] if n else None}})


async def _sync_tables(conn: psycopg.Connection, embedder: EmbeddingProvider, tables: list[TableInfo], force: bool) -> tuple[int, int]:
    existing = dict(conn.execute("SELECT table_name, content_hash FROM agent_meta.schema_chunks").fetchall())
    texts = {t.name: t.render() for t in tables}
    stale = [t for t in tables if force or existing.get(t.name) != _hash(embedder, texts[t.name])]
    vectors = await embedder.embed([texts[t.name] for t in stale], kind="document") if stale else []
    for t, vec in zip(stale, vectors):
        conn.execute(
            """INSERT INTO agent_meta.schema_chunks (table_name, content, referenced_tables, content_hash, embedding)
               VALUES (%s, %s, %s, %s, %s::vector)
               ON CONFLICT (table_name) DO UPDATE SET content = EXCLUDED.content,
                   referenced_tables = EXCLUDED.referenced_tables, content_hash = EXCLUDED.content_hash,
                   embedding = EXCLUDED.embedding, updated_at = now()""",
            (t.name, texts[t.name], list(t.referenced_tables), _hash(embedder, texts[t.name]), vector_literal(vec)),
        )
    conn.execute("DELETE FROM agent_meta.schema_chunks WHERE table_name <> ALL(%s)", ([t.name for t in tables],))
    return len(stale), len(tables)


async def _sync_few_shots(conn: psycopg.Connection, embedder: EmbeddingProvider, force: bool) -> tuple[int, int]:
    existing = dict(conn.execute("SELECT question, content_hash FROM agent_meta.few_shot_examples").fetchall())
    stale = [s for s in FEW_SHOT_SEEDS if force or existing.get(s.question) != _hash(embedder, s.question)]
    vectors = await embedder.embed([s.question for s in stale], kind="document") if stale else []
    for s, vec in zip(stale, vectors):
        conn.execute(
            """INSERT INTO agent_meta.few_shot_examples (question, sql, difficulty, tags, content_hash, embedding)
               VALUES (%s, %s, %s, %s, %s, %s::vector)
               ON CONFLICT (question) DO UPDATE SET sql = EXCLUDED.sql, difficulty = EXCLUDED.difficulty,
                   tags = EXCLUDED.tags, content_hash = EXCLUDED.content_hash,
                   embedding = EXCLUDED.embedding, updated_at = now()""",
            (s.question, s.sql, s.difficulty, list(s.tags), _hash(embedder, s.question), vector_literal(vec)),
        )
    conn.execute("DELETE FROM agent_meta.few_shot_examples WHERE question <> ALL(%s)", ([s.question for s in FEW_SHOT_SEEDS],))
    return len(stale), len(FEW_SHOT_SEEDS)


async def run(settings: Settings, *, validate: bool = True, force: bool = False) -> dict[str, int]:
    embedder = get_embedder(settings)
    if validate:
        validate_few_shots(settings)
    started = time.perf_counter()
    with connect(settings, "admin") as conn:  # single transaction: all-or-nothing
        apply_migrations(conn)
        tables = introspect(conn)
        t_new, t_total = await _sync_tables(conn, embedder, tables, force)
        f_new, f_total = await _sync_few_shots(conn, embedder, force)
    summary = {"tables_total": t_total, "tables_embedded": t_new, "examples_total": f_total, "examples_embedded": f_new}
    log.info("ingest complete", extra={"ctx": {**summary, "provider": embedder.name, "model": embedder.model,
                                               "seconds": round(time.perf_counter() - started, 2)}})
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest schema + few-shot examples into pgvector.")
    parser.add_argument("--skip-validate", action="store_true", help="do not execute few-shot SQL before storing")
    parser.add_argument("--force", action="store_true", help="re-embed everything")
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings.log_level)
    asyncio.run(run(settings, validate=not args.skip_validate, force=args.force))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
