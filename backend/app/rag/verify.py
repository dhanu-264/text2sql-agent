"""Phase 2 verification:  python -m app.rag.verify"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass

import psycopg
from psycopg import errors

from app.core.config import get_settings
from app.db.connection import connect, create_async_pool
from app.rag.embeddings import get_embedder
from app.rag.few_shot import FEW_SHOT_SEEDS
from app.rag.retriever import SchemaRetriever

# (question, tables that MUST be in the retrieved context)
PROBES: tuple[tuple[str, frozenset[str]], ...] = (
    ("What was our monthly recurring revenue from paid invoices?", frozenset({"invoices"})),
    ("How many support tickets were opened per category?", frozenset({"support_tickets"})),
    ("Which marketing campaigns brought in the most new users?", frozenset({"marketing_campaigns", "users"})),
    ("Show refunded payments broken down by payment method", frozenset({"payments"})),
    ("Which products sold the most units?", frozenset({"products", "order_items"})),
    ("Which plans have the most active subscriptions?", frozenset({"plans", "subscriptions"})),
    ("What is the average order value by organization country?", frozenset({"orders", "organizations"})),
    ("Average customer satisfaction score for resolved tickets by priority", frozenset({"support_tickets"})),
    ("User retention by signup cohort based on login events", frozenset({"events", "users"})),
    ("Which organizations churned and why did they cancel?", frozenset({"organizations", "subscriptions"})),
    ("Total ad spend per marketing channel", frozenset({"marketing_campaigns"})),
    ("Which customers have overdue unpaid invoices?", frozenset({"invoices", "organizations"})),
)
MIN_RECALL = 0.80


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    gate: bool = True  # False = informational, never fails the run


async def _probe_checks() -> list[Check]:
    settings = get_settings()
    pool = create_async_pool(settings, "admin", max_size=2)
    await pool.open(wait=True)
    checks: list[Check] = []
    try:
        retriever = SchemaRetriever(pool, get_embedder(settings), settings)
        hits, latencies = 0, []
        for question, expected in PROBES:
            res = await retriever.retrieve(question)
            got = {t.name for t in res.tables}
            ok = expected <= got
            hits += ok
            latencies.append(res.timings_ms["total"])
            checks.append(Check(f"probe: {question[:58]}", ok, f"expected={sorted(expected)} got={sorted(got)}", gate=False))
        recall = hits / len(PROBES)
        checks.append(Check(f"schema recall@{settings.retrieval_max_tables} >= {MIN_RECALL:.0%}", recall >= MIN_RECALL,
                            f"{hits}/{len(PROBES)} = {recall:.0%}"))
        p50 = sorted(latencies)[len(latencies) // 2]
        checks.append(Check("median retrieval latency < 250ms", p50 < 250, f"{p50:.1f} ms"))
        res = await retriever.retrieve("How many users signed up each month?")
        checks.append(Check("returns k few-shot examples", len(res.examples) == settings.retrieval_few_shot_k,
                            f"{len(res.examples)} examples"))
        checks.append(Check("tables capped at max_tables", len(res.tables) <= settings.retrieval_max_tables,
                            f"{len(res.tables)} tables"))
    finally:
        await pool.close()
    return checks


def main() -> int:
    settings = get_settings()
    checks: list[Check] = []
    try:
        with connect(settings, "admin", autocommit=True) as conn:
            n_tables = conn.execute("SELECT count(*) FROM agent_meta.schema_chunks").fetchone()[0]  # type: ignore[index]
            n_shots = conn.execute("SELECT count(*) FROM agent_meta.few_shot_examples").fetchone()[0]  # type: ignore[index]
            checks.append(Check("12 schema chunks stored", n_tables == 12, f"{n_tables}"))
            checks.append(Check(f"{len(FEW_SHOT_SEEDS)} few-shot examples stored", n_shots == len(FEW_SHOT_SEEDS), f"{n_shots}"))
        with connect(settings, "readonly", autocommit=True) as ro:
            try:
                ro.execute("SELECT * FROM agent_meta.schema_chunks")
                checks.append(Check("readonly_agent cannot read agent_meta", False, "SELECT succeeded"))
            except errors.InsufficientPrivilege:
                checks.append(Check("readonly_agent cannot read agent_meta", True, "InsufficientPrivilege"))
        checks.extend(asyncio.run(_probe_checks()))
    except (psycopg.OperationalError, psycopg.errors.UndefinedTable) as exc:
        print(f"{type(exc).__name__}: {exc}\n(did you run `make ingest`?)", file=sys.stderr)
        return 2
    width = max(len(c.name) for c in checks)
    for c in checks:
        label = ("PASS" if c.ok else "FAIL") if c.gate else ("hit " if c.ok else "miss")
        print(f"[{label}] {c.name.ljust(width)}  {c.detail}")
    gated = [c for c in checks if c.gate]
    failed = [c for c in gated if not c.ok]
    print(f"\n{len(gated) - len(failed)}/{len(gated)} gated checks passed (probe lines are informational)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
