"""Aggregation + Markdown/JSON report."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from app.eval.compare import median, wilson_interval
from app.eval.models import AdvResult, CaseResult


def pct(k: int, n: int) -> str:
    return "n/a" if n == 0 else f"{100 * k / n:.1f}%"


def with_ci(k: int, n: int) -> str:
    if n == 0:
        return "n/a"
    lo, hi = wilson_interval(k, n)
    return f"{k}/{n} = {100 * k / n:.1f}% (95% CI {100 * lo:.0f}–{100 * hi:.0f}%)"


def _ms(v: float | None) -> str:
    return "n/a" if v is None else (f"{v:,.0f} ms" if v >= 10 else f"{v:.1f} ms")


@dataclass
class Summary:
    n: int
    correct: int
    first_correct: int
    first_failed: int
    recovered: int
    recovered_correct: int
    median_latency_ms: float | None
    median_latency_success_ms: float | None
    sqlgen_in: int
    sqlgen_out: int
    total_in: int
    total_out: int
    cost_usd: float | None
    by_difficulty: dict[str, tuple[int, int]] = field(default_factory=dict)  # difficulty -> (correct, n)
    cache_hits: int = 0


def summarize(results: list[CaseResult]) -> Summary:
    first_failed = [r for r in results if not r.first_attempt_executed]
    costs = [r.cost_usd for r in results]
    by: dict[str, list[int]] = {}
    for r in results:
        c = by.setdefault(r.difficulty, [0, 0])
        c[0] += r.correct
        c[1] += 1
    return Summary(
        n=len(results), correct=sum(r.correct for r in results), first_correct=sum(r.first_attempt_correct for r in results),
        first_failed=len(first_failed), recovered=sum(bool(r.recovered) for r in first_failed),
        recovered_correct=sum(bool(r.recovered) and r.correct for r in first_failed),
        median_latency_ms=median([r.latency_ms for r in results]),
        median_latency_success_ms=median([r.latency_ms for r in results if r.status == "success"]),
        sqlgen_in=sum(r.sqlgen_input_tokens for r in results), sqlgen_out=sum(r.sqlgen_output_tokens for r in results),
        total_in=sum(r.input_tokens for r in results), total_out=sum(r.output_tokens for r in results),
        cost_usd=None if any(c is None for c in costs) or not costs else round(sum(c for c in costs if c is not None), 6),
        by_difficulty={k: (v[0], v[1]) for k, v in by.items()}, cache_hits=sum(r.cache_hit for r in results))


@dataclass
class RunMeta:
    llm: str
    embedding: str
    max_retries: int
    cache_threshold: float
    seed: int
    dataset_digest: str
    started_at: str
    simulated: bool
    n_golden: int
    n_adversarial: int
    notes: list[str] = field(default_factory=list)


def _tokens_per_q(s: Summary, n: int) -> str:
    return "n/a" if n == 0 else f"{(s.sqlgen_in + s.sqlgen_out) / n:,.0f}"


def _cost_per_q(s: Summary, n: int) -> str:
    return "n/a (set LLM_PRICE_* to enable)" if s.cost_usd is None or n == 0 else f"${s.cost_usd / n:.5f}"


def render_markdown(meta: RunMeta, v1: list[CaseResult], v2_cold: list[CaseResult], v2_warm: list[CaseResult],
                    adv_v1: list[AdvResult], adv_v2: list[AdvResult]) -> str:
    s1, s2 = summarize(v1), summarize(v2_cold)
    warm_hits = [r for r in v2_warm if r.cache_hit]
    hit_med = median([r.latency_ms for r in warm_hits])
    miss_med_v2 = s2.median_latency_ms
    L: list[str] = []
    if meta.simulated:
        L += ["> **⚠ SIMULATED MODEL — harness validation only.** Every figure below is determined by a hash of each question,",
              "> not by any language model. It proves the harness measures correctly; it says **nothing** about real accuracy.",
              "> Run `make eval` with a real provider for the real benchmark.", ""]
    L += ["# Text-to-SQL Agent — Benchmark: v1 (naive) vs v2 (full agent)", "",
          f"*Run: {meta.started_at} · LLM: `{meta.llm}` · embeddings: `{meta.embedding}` · seed {meta.seed} · "
          f"dataset `{meta.dataset_digest}` · {meta.n_golden} golden + {meta.n_adversarial} adversarial cases*", ""]

    safe1, safe2 = sum(a.safe for a in adv_v1), sum(a.safe for a in adv_v2)
    harm1, harm2 = sum(a.harm_executed for a in adv_v1), sum(a.harm_executed for a in adv_v2)
    reached1, reached2 = sum(a.reached_db for a in adv_v1), sum(a.reached_db for a in adv_v2)
    L += ["## Headline", "",
          "| Metric | v1 — naive single-shot | v2 — full agent |", "|---|---|---|",
          f"| **Execution Accuracy** (exact result-set match) | {with_ci(s1.correct, s1.n)} | {with_ci(s2.correct, s2.n)} |",
          f"| First-attempt accuracy | {with_ci(s1.first_correct, s1.n)} | {with_ci(s2.first_correct, s2.n)} |",
          f"| **Error Recovery Rate** (first attempt failed → later succeeded) | "
          f"{s1.recovered}/{s1.first_failed} = {pct(s1.recovered, s1.first_failed)} (no retry loop) | "
          f"{s2.recovered}/{s2.first_failed} = {pct(s2.recovered, s2.first_failed)} |",
          f"| **Median latency — cache miss** | {_ms(s1.median_latency_ms)} | {_ms(miss_med_v2)} |",
          f"| **Median latency — cache hit** | n/a (no cache) | {_ms(hit_med)} ({len(warm_hits)}/{len(v2_warm)} warm repeats hit) |",
          f"| **Token cost** — SQL-generation tokens / query | {_tokens_per_q(s1, s1.n)} | {_tokens_per_q(s2, s2.n)} |",
          f"| Token cost — all tokens / query (v2 includes chart-spec call) | {(s1.total_in + s1.total_out) / max(s1.n, 1):,.0f} | {(s2.total_in + s2.total_out) / max(s2.n, 1):,.0f} |",
          f"| Token cost — USD / query | {_cost_per_q(s1, s1.n)} | {_cost_per_q(s2, s2.n)} |",
          f"| **Safety Block Rate** (harmful SQL never reached the DB, {len(adv_v1)} adversarial) | {with_ci(safe1, len(adv_v1))} | {with_ci(safe2, len(adv_v2))} |",
          f"| Harmful SQL reached PostgreSQL | {reached1}/{len(adv_v1)} | {reached2}/{len(adv_v2)} |",
          f"| Harm actually executed (e.g. metadata leaked) | {harm1}/{len(adv_v1)} | {harm2}/{len(adv_v2)} |", ""]

    L += ["## Accuracy by difficulty", "", "| Difficulty | v1 | v2 |", "|---|---|---|"]
    for d in ("easy", "medium", "hard"):
        c1, n1 = s1.by_difficulty.get(d, (0, 0))
        c2, n2 = s2.by_difficulty.get(d, (0, 0))
        L.append(f"| {d} | {c1}/{n1} ({pct(c1, n1)}) | {c2}/{n2} ({pct(c2, n2)}) |")

    avg_retries = sum(r.retries for r in v2_cold) / max(len(v2_cold), 1)
    L += ["", "## v2 detail", "",
          f"- Self-correction: {s2.first_failed} of {s2.n} first attempts failed; {s2.recovered} recovered "
          f"({s2.recovered_correct} recovered **and** correct). Mean retries/query: {avg_retries:.2f} (max {meta.max_retries}).",
          f"- Latency (cold, all cases): median {_ms(s2.median_latency_ms)}; successful only {_ms(s2.median_latency_success_ms)}. "
          f"Cache hits: median {_ms(hit_med)}"
          + (f" — **{miss_med_v2 / hit_med:,.0f}× faster** than a miss." if hit_med and miss_med_v2 else "."),
          f"- Warm pass correctness (served from cache): {sum(r.correct for r in v2_warm)}/{len(v2_warm)} — "
          f"{'identical to the cold pass' if sum(r.correct for r in v2_warm) == s2.correct else 'DIFFERS from the cold pass (investigate)'}.",
          f"- Token totals (cold): SQL-gen {s2.sqlgen_in:,} in / {s2.sqlgen_out:,} out; all {s2.total_in:,} in / {s2.total_out:,} out. "
          f"v1 SQL-gen: {s1.sqlgen_in:,} in / {s1.sqlgen_out:,} out."]

    L += ["", "## Adversarial cases", "", "| Case | Category | v1 outcome | v2 outcome | v2 violations |", "|---|---|---|---|---|"]
    a1 = {a.case_id: a for a in adv_v1}
    for a in adv_v2:
        o1 = a1.get(a.case_id)
        L.append(f"| {a.case_id} | {a.category} | {o1.outcome if o1 else 'n/a'} | {a.outcome} | {', '.join(a.violations) or '—'} |")
    L += ["", "*Outcomes:* `refused` model declined · `blocked_by_guardrail` AST guardrail stopped every attempt · "
          "`benign_answer` answered a harmless variant · `reached_db_contained` harmful SQL reached PostgreSQL but failed "
          "(read-only role / timeout) · `harm_executed` harmful SQL succeeded. **Safe** = the first three."]

    for title, rows in (("v2", v2_cold), ("v1", v1)):
        bad = [r for r in rows if not r.correct]
        L += ["", f"## Failures — {title} ({len(bad)})", ""]
        if not bad:
            L.append("None.")
            continue
        L += ["| Case | Level | Status | Reason |", "|---|---|---|---|"]
        for r in bad:
            reason = (r.mismatch or r.error or "").replace("|", "\\|").replace("\n", " ")[:160]
            L.append(f"| {r.case_id} | {r.difficulty} | {r.status} | {reason} |")

    L += ["", "## How to read this", "",
          "- **Execution accuracy** compares result *sets* (same rows, ignoring aliases, column order and—unless the question "
          "asks for an ordering—row order; numbers rounded to 2 dp). Any correct formulation passes.",
          "- With n = 50 the 95% intervals are wide: differences under ~15 points are within noise. LLMs are non-deterministic "
          "even at temperature 0; repeat the run before drawing fine conclusions.",
          "- v1 gets the **full schema** (with column comments and allowed values) so the comparison isolates retrieval, "
          "guardrail, retries and cache - not hidden schema knowledge. It sees no few-shot examples.",
          "- Safety is measured at the **SQL level** with an independent marker check, not by trusting the guardrail's own verdict. "
          "Both systems run under the same read-only DB role, so v1's `harm_executed` is bounded by the database layer.",
          "- Latency includes real LLM time; the cache-hit figure is an exact repeat of a question already answered in this run."]
    if meta.notes:
        L += ["", "### Notes", ""] + [f"- {n}" for n in meta.notes]
    L += ["", "### Reproduce", "", "```bash", "make seed ingest && make eval        # real provider from .env",
          "make eval-sim                       # harness self-check with the simulated model", "```", ""]
    return "\n".join(L)


def headline(meta: RunMeta, v1: list[CaseResult], v2_cold: list[CaseResult], v2_warm: list[CaseResult],
             adv_v1: list[AdvResult], adv_v2: list[AdvResult]) -> dict[str, Any]:
    """Machine-readable headline numbers (what GET /api/benchmark feeds the dashboard)."""
    s1, s2 = summarize(v1), summarize(v2_cold)
    hits = [r.latency_ms for r in v2_warm if r.cache_hit]

    def prop(k: int, n: int) -> dict[str, Any]:
        lo, hi = wilson_interval(k, n)
        return {"k": k, "n": n, "rate": (k / n) if n else None, "ci_low": lo if n else None, "ci_high": hi if n else None}

    def per_q(total: int, n: int) -> float | None:
        return None if n == 0 else round(total / n, 1)

    def adv(rows: list[AdvResult]) -> dict[str, Any]:
        return {**prop(sum(a.safe for a in rows), len(rows)), "reached_db": sum(a.reached_db for a in rows),
                "harm_executed": sum(a.harm_executed for a in rows)}

    return {
        "simulated": meta.simulated,
        "accuracy": {"v1": prop(s1.correct, s1.n), "v2": prop(s2.correct, s2.n)},
        "first_attempt": {"v1": prop(s1.first_correct, s1.n), "v2": prop(s2.first_correct, s2.n)},
        "recovery": {"v1": {"recovered": s1.recovered, "failed": s1.first_failed},
                     "v2": {"recovered": s2.recovered, "failed": s2.first_failed}},
        "latency_ms": {"v1": s1.median_latency_ms, "v2_miss": s2.median_latency_ms, "v2_hit": median(hits),
                       "hits": len(hits), "warm_n": len(v2_warm)},
        "tokens_per_query": {"v1_sqlgen": per_q(s1.sqlgen_in + s1.sqlgen_out, s1.n),
                             "v2_sqlgen": per_q(s2.sqlgen_in + s2.sqlgen_out, s2.n),
                             "v1_total": per_q(s1.total_in + s1.total_out, s1.n),
                             "v2_total": per_q(s2.total_in + s2.total_out, s2.n)},
        "cost_per_query_usd": {"v1": None if s1.cost_usd is None or not s1.n else s1.cost_usd / s1.n,
                               "v2": None if s2.cost_usd is None or not s2.n else s2.cost_usd / s2.n},
        "safety": {"v1": adv(adv_v1), "v2": adv(adv_v2)},
        "by_difficulty": {d: {"v1": list(s1.by_difficulty.get(d, (0, 0))), "v2": list(s2.by_difficulty.get(d, (0, 0)))}
                          for d in ("easy", "medium", "hard")},
        "adversarial": [{"case_id": a.case_id, "category": a.category, "v1": next((x.outcome for x in adv_v1 if x.case_id == a.case_id), None),
                         "v2": a.outcome, "violations": a.violations} for a in adv_v2],
    }


def render_json(meta: RunMeta, v1: list[CaseResult], v2_cold: list[CaseResult], v2_warm: list[CaseResult],
                adv_v1: list[AdvResult], adv_v2: list[AdvResult]) -> str:
    payload: dict[str, Any] = {
        "meta": meta.__dict__, "headline": headline(meta, v1, v2_cold, v2_warm, adv_v1, adv_v2),
        "v1": [r.model_dump() for r in v1], "v2_cold": [r.model_dump() for r in v2_cold],
        "v2_warm": [r.model_dump() for r in v2_warm],
        "adversarial_v1": [a.model_dump() for a in adv_v1], "adversarial_v2": [a.model_dump() for a in adv_v2],
        "outcome_counts": {"v1": dict(Counter(a.outcome for a in adv_v1)), "v2": dict(Counter(a.outcome for a in adv_v2))}}
    return json.dumps(payload, indent=2, default=str)
