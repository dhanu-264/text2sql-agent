"""Benchmark runner.

    python -m app.eval.run                     # real provider from .env  (LLM_PROVIDER + key)  -> reports/benchmark.md
    python -m app.eval.run --simulate          # deterministic stand-in model: validates the HARNESS, not a model
    options: --cases E01,M02  --limit N  --no-v1  --no-adversarial  --no-cache  --concurrency 1  --out PATH  --json-out PATH
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from app.agent.runtime import AgentRuntime
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.connection import connect
from app.db.generators import build_dataset
from app.eval.baseline import V1Baseline
from app.eval.golden import ADVERSARIAL, GOLDEN
from app.eval.harness import EvalHarness
from app.eval.report import RunMeta, render_json, render_markdown
from app.eval.simulated_llm import SimulatedLLM
from app.llm.providers import get_llm
from app.rag.introspect import introspect

log = logging.getLogger("eval")


async def amain(args: argparse.Namespace) -> int:
    settings = get_settings()
    run_id = uuid.uuid4().hex[:8]
    settings = settings.model_copy(update={"cache_namespace": f"eval-{run_id}", "cache_enabled": not args.no_cache})
    configure_logging("WARNING" if not args.verbose else settings.log_level)

    cases = [c for c in GOLDEN if not args.cases or c.id in set(args.cases.split(","))]
    if args.limit:
        cases = cases[: args.limit]
    adversarial = [] if args.no_adversarial else list(ADVERSARIAL)
    if not cases:
        print("no golden cases selected", file=sys.stderr)
        return 2

    llm = SimulatedLLM(GOLDEN, ADVERSARIAL) if args.simulate else get_llm(settings)
    try:
        with connect(settings, "admin", autocommit=True) as conn:
            if conn.execute("SELECT to_regclass('agent_meta.schema_chunks')").fetchone()[0] is None:  # type: ignore[index]
                print("agent_meta is missing: run `make ingest` first", file=sys.stderr)
                return 2
            schema_text = "\n\n".join(t.render() for t in introspect(conn))
    except psycopg.OperationalError as exc:
        print(f"cannot reach PostgreSQL: {exc}", file=sys.stderr)
        return 2

    notes: list[str] = []
    async with AgentRuntime(settings, llm) as rt:
        if settings.cache_enabled and not (rt.redis and await rt.health() and (await rt.health())["redis"]):
            print("Redis is unreachable but the cache pass is enabled; start Redis or pass --no-cache", file=sys.stderr)
            return 2
        executor = rt.agent.deps.executor
        v1 = None if args.no_v1 else V1Baseline(llm, executor, schema_text, max_tokens=settings.llm_max_tokens,
                                                temperature=settings.llm_temperature)
        harness = EvalHarness(v1=v1, v2=rt.agent, executor=executor, settings=settings, concurrency=args.concurrency)
        print(f"computing gold results for {len(cases)} cases ...", flush=True)
        gold = await harness.compute_gold(cases)
        v1_res = await harness.run_v1(cases, gold) if v1 else []
        print(f"v1 done ({len(v1_res)})", flush=True)
        cold = await harness.run_v2(cases, gold, "cold")
        print(f"v2 cold done ({len(cold)})", flush=True)
        warm = await harness.run_v2(cases, gold, "warm") if settings.cache_enabled else []
        print(f"v2 warm done ({len(warm)})", flush=True)
        adv1 = await harness.run_adversarial("v1", adversarial) if v1 and adversarial else []
        adv2 = await harness.run_adversarial("v2", adversarial) if adversarial else []
        if rt.cache is not None:
            await rt.cache.flush()
    if not settings.cache_enabled:
        notes.append("Cache pass skipped (--no-cache): no cache-hit latency was measured.")
    if len(cases) < len(GOLDEN):
        notes.append(f"Subset run: {len(cases)} of {len(GOLDEN)} golden cases.")
    if args.concurrency > 1:
        notes.append(f"Run with concurrency {args.concurrency}: latencies include queueing under load.")

    meta = RunMeta(
        llm=f"{llm.name}:{llm.model}", embedding=settings.embedding_provider, max_retries=settings.agent_max_retries,
        cache_threshold=settings.cache_similarity_threshold, seed=settings.seed,
        dataset_digest=build_dataset(settings.seed, settings.seed_end_date, settings.seed_scale).digest()[:12],
        started_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), simulated=args.simulate,
        n_golden=len(cases), n_adversarial=len(adversarial), notes=notes)
    md = render_markdown(meta, v1_res, cold, warm, adv1, adv2)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md)
    Path(args.json_out).write_text(render_json(meta, v1_res, cold, warm, adv1, adv2))
    print("\n" + md.split("## Accuracy by difficulty")[0])
    print(f"wrote {out} and {args.json_out}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--simulate", action="store_true", help="use the deterministic simulated model (harness validation only)")
    p.add_argument("--cases", help="comma-separated golden ids, e.g. E01,M05")
    p.add_argument("--limit", type=int)
    p.add_argument("--no-v1", action="store_true")
    p.add_argument("--no-adversarial", action="store_true")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--out", default="reports/benchmark.md")
    p.add_argument("--json-out", default="reports/benchmark.json")
    p.add_argument("--verbose", action="store_true")
    return asyncio.run(amain(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
