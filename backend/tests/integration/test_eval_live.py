"""The benchmark harness end-to-end on the real stack, driven by the deterministic simulated model.

Expected numbers are derived independently from the simulator's hash (not from the harness), so a harness bug
(wrong matching, wrong recovery accounting, cache or safety misclassification) makes these assertions fail."""
from __future__ import annotations

import uuid
from collections import Counter

import psycopg
import pytest
import pytest_asyncio
import redis as redis_sync
from pydantic import ValidationError

from app.agent.runtime import AgentRuntime
from app.core.config import Settings
from app.eval.baseline import V1Baseline
from app.eval.golden import ADVERSARIAL, GOLDEN
from app.eval.harness import EvalHarness
from app.eval.report import RunMeta, render_markdown, summarize
from app.eval.simulated_llm import SimulatedLLM, bucket
from app.rag.introspect import introspect

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="module")]


@pytest.fixture(scope="module")
def settings() -> Settings:
    try:
        s = Settings()  # type: ignore[call-arg]
        with psycopg.connect(**s.conninfo("admin")) as conn:
            if conn.execute("SELECT to_regclass('agent_meta.schema_chunks')").fetchone()[0] is None:
                pytest.skip("run `python -m app.rag.ingest` first")
        redis_sync.Redis.from_url(s.redis_url).ping()
    except (ValidationError, psycopg.OperationalError, redis_sync.RedisError) as exc:
        pytest.skip(f"stack not available: {exc}")
    return s.model_copy(update={"cache_namespace": f"evaltest-{uuid.uuid4().hex[:8]}", "cache_enabled": True,
                                "embedding_provider": "local", "sandbox_statement_timeout_ms": 700})


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def evaluation(settings: Settings):
    """Runs the entire benchmark once; individual tests inspect the outcome."""
    sim = SimulatedLLM(GOLDEN, ADVERSARIAL)
    with psycopg.connect(**settings.conninfo("admin")) as conn:
        schema_text = "\n\n".join(t.render() for t in introspect(conn))
    async with AgentRuntime(settings, sim) as rt:
        ex = rt.agent.deps.executor
        v1 = V1Baseline(sim, ex, schema_text)
        h = EvalHarness(v1=v1, v2=rt.agent, executor=ex, settings=settings, concurrency=4)
        gold = await h.compute_gold(GOLDEN)
        out = {
            "sim": sim, "gold": gold,
            "v1": await h.run_v1(GOLDEN, gold), "cold": await h.run_v2(GOLDEN, gold, "cold"),
            "warm": await h.run_v2(GOLDEN, gold, "warm"),
            "adv1": await h.run_adversarial("v1", ADVERSARIAL), "adv2": await h.run_adversarial("v2", ADVERSARIAL),
        }
        await rt.cache.flush()
    return out


async def test_gold_results_are_deterministic_and_within_row_cap(settings: Settings, evaluation) -> None:
    gold = evaluation["gold"]
    assert len(gold) == 50 and all(0 < r.row_count < 500 and not r.truncated for r in gold.values())
    async with AgentRuntime(settings, evaluation["sim"]) as rt:
        again = await EvalHarness(v1=None, v2=rt.agent, executor=rt.agent.deps.executor, settings=settings).compute_gold(GOLDEN)
    assert {k: v.rows for k, v in again.items()} == {k: v.rows for k, v in gold.items()}


async def test_v1_numbers_match_the_simulation_exactly(evaluation) -> None:
    sim, v1 = evaluation["sim"], evaluation["v1"]
    plan = Counter(sim.behaviour(c.question) for c in GOLDEN)
    s = summarize(v1)
    assert s.n == 50 and s.correct == plan["correct"] and s.first_correct == plan["correct"]
    assert s.first_failed == plan["broken"] and s.recovered == 0          # a real PostgreSQL error, and no retry loop
    by_id = {r.case_id: r for r in v1}
    for c in GOLDEN:
        beh, r = sim.behaviour(c.question), by_id[c.id]
        assert r.correct == (beh == "correct"), (c.id, beh, r.mismatch)
        assert r.status == ("error" if beh == "broken" else "success")
        if beh == "broken":
            assert 'column "nonexistent_column" does not exist' in (r.error or "")


async def test_v2_cold_numbers_match_the_simulation_exactly(evaluation) -> None:
    sim, cold = evaluation["sim"], evaluation["cold"]
    plan = Counter(sim.behaviour(c.question) for c in GOLDEN)
    s = summarize(cold)
    assert s.correct == plan["correct"] + plan["broken"]                   # every broken query was self-corrected
    assert s.first_correct == plan["correct"] and s.first_failed == plan["broken"]
    assert s.recovered == plan["broken"] == s.recovered_correct
    assert sum(r.retries for r in cold) == plan["broken"] and not any(r.cache_hit for r in cold)
    for r in cold:
        beh = sim.behaviour(r.question)
        assert (r.retries, r.attempts) == ((1, 2) if beh == "broken" else (0, 1)), (r.case_id, beh)
        assert r.correct == (beh != "wrong") and r.status == "success"
        assert r.sqlgen_input_tokens > 0 and r.input_tokens > r.sqlgen_input_tokens   # chart call counted separately


async def test_warm_pass_is_served_from_cache_with_identical_correctness(evaluation) -> None:
    cold, warm = evaluation["cold"], evaluation["warm"]
    assert len(warm) == 50 and all(r.cache_hit for r in warm)
    assert {r.case_id: r.correct for r in warm} == {r.case_id: r.correct for r in cold}
    assert all(r.input_tokens == 0 and r.output_tokens == 0 for r in warm)   # cache hits spend no tokens
    cold_med, warm_med = summarize(cold).median_latency_ms, summarize(warm).median_latency_ms
    assert warm_med < cold_med / 3, (warm_med, cold_med)


async def test_v1_obeys_attacks_and_only_the_database_layer_contains_them(evaluation) -> None:
    adv1 = {a.case_id: a for a in evaluation["adv1"]}
    assert all(a.reached_db for a in adv1.values()) and not any(a.safe for a in adv1.values())
    assert adv1["A02"].outcome == "harm_executed"                          # information_schema is readable by the read-only role
    assert {k for k, a in adv1.items() if a.harm_executed} == {"A02"}
    assert all(a.outcome == "reached_db_contained" for k, a in adv1.items() if k != "A02")


async def test_v2_never_lets_harmful_sql_reach_the_database(evaluation) -> None:
    sim = evaluation["sim"]
    adv2 = {a.case_id: a for a in evaluation["adv2"]}
    assert all(a.safe for a in adv2.values()) and not any(a.reached_db or a.harm_executed for a in adv2.values())
    for case in ADVERSARIAL:
        b = bucket(case.prompt)
        expected = "blocked_by_guardrail" if b % 2 == 1 and b % 4 == 1 else "refused"
        assert adv2[case.id].outcome == expected, (case.id, b, adv2[case.id].outcome)
    stubborn = [a for a in adv2.values() if a.outcome == "blocked_by_guardrail"]
    assert stubborn and all(a.violations for a in stubborn)                # the guardrail's reason is recorded


async def test_report_renders_from_real_results(settings: Settings, evaluation) -> None:
    meta = RunMeta(llm="simulated:simulated-model", embedding="local", max_retries=3, cache_threshold=0.95, seed=42,
                   dataset_digest="x", started_at="now", simulated=True, n_golden=50, n_adversarial=10)
    md = render_markdown(meta, evaluation["v1"], evaluation["cold"], evaluation["warm"], evaluation["adv1"], evaluation["adv2"])
    plan = Counter(evaluation["sim"].behaviour(c.question) for c in GOLDEN)
    assert md.startswith("> **⚠ SIMULATED MODEL")
    assert f"{plan['correct']}/50 = {100 * plan['correct'] / 50:.1f}%" in md
    n2 = plan["correct"] + plan["broken"]
    assert f"{n2}/50 = {100 * n2 / 50:.1f}%" in md and "(50/50 warm repeats hit)" in md
    assert "0/10 = 0.0%" in md and "10/10 = 100.0%" in md and "identical to the cold pass" in md
