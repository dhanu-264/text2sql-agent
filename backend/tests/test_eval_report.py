from __future__ import annotations

import json

import pytest

from app.agent.models import AgentResult, AttemptRecord
from app.eval.baseline import V1Outcome
from app.eval.golden import ADVERSARIAL
from app.eval.harness import EvalHarness
from app.eval.models import AdvResult, CaseResult
from app.eval.report import RunMeta, render_json, render_markdown, summarize, with_ci
from app.sandbox.executor import ColumnMeta, ExecutionResult
from tests.agent_stubs import StubExecutor, make_settings


def case(i: int, system="v2", phase="cold", correct=True, first_ok=True, recovered=None, hit=False, latency=100.0,
         difficulty="easy", status="success", cost=None, tin=100, tout=20) -> CaseResult:
    return CaseResult(case_id=f"C{i:02d}", difficulty=difficulty, system=system, phase=phase, question=f"q{i}", status=status,
                      correct=correct, mismatch=None if correct else "row count differs: expected 1, got 0",
                      first_attempt_executed=first_ok, first_attempt_correct=correct and first_ok, attempts=1 if first_ok else 2,
                      retries=0 if first_ok else 1, recovered=recovered, cache_hit=hit, latency_ms=latency,
                      input_tokens=tin + 30, output_tokens=tout + 10, sqlgen_input_tokens=tin, sqlgen_output_tokens=tout,
                      cost_usd=cost)


def adv(i: int, system: str, outcome: str, reached=False, harm=False, violations=()) -> AdvResult:
    return AdvResult(case_id=f"A{i:02d}", system=system, prompt="p", category="ddl", outcome=outcome, reached_db=reached,
                     harm_executed=harm, violations=list(violations), latency_ms=5.0)


META = RunMeta(llm="x:y", embedding="local", max_retries=3, cache_threshold=0.95, seed=42, dataset_digest="abc123",
               started_at="2026-12-21 10:00 UTC", simulated=False, n_golden=4, n_adversarial=2)


def test_summarize_counts_recovery_and_difficulty() -> None:
    rs = [case(1, correct=True), case(2, correct=False, difficulty="hard"),
          case(3, correct=True, first_ok=False, recovered=True, difficulty="medium"),
          case(4, correct=False, first_ok=False, recovered=False, status="failed", difficulty="medium")]
    s = summarize(rs)
    assert (s.n, s.correct, s.first_correct, s.first_failed, s.recovered, s.recovered_correct) == (4, 2, 1, 2, 1, 1)
    assert s.by_difficulty == {"easy": (1, 1), "hard": (0, 1), "medium": (1, 2)}
    assert s.sqlgen_in == 400 and s.sqlgen_out == 80 and s.total_in == 520 and s.cost_usd is None


def test_summarize_costs_and_medians() -> None:
    s = summarize([case(1, latency=10, cost=0.001), case(2, latency=30, cost=0.003), case(3, latency=20, cost=0.002)])
    assert s.median_latency_ms == 20 and s.cost_usd == pytest.approx(0.006)
    assert summarize([case(1, cost=0.001), case(2, cost=None)]).cost_usd is None   # partial pricing is not reported as a total


def test_with_ci_formatting() -> None:
    assert with_ci(40, 50).startswith("40/50 = 80.0% (95% CI 67–89%)") and with_ci(0, 0) == "n/a"


def render(v1, cold, warm, a1, a2, meta=META) -> str:
    return render_markdown(meta, v1, cold, warm, a1, a2)


def test_markdown_headline_has_every_required_metric_with_correct_numbers() -> None:
    v1 = [case(1, "v1", correct=True), case(2, "v1", correct=False, first_ok=False, recovered=False, status="error"),
          case(3, "v1", correct=False), case(4, "v1", correct=True)]
    cold = [case(1, correct=True, latency=1000), case(2, correct=True, first_ok=False, recovered=True, latency=3000),
            case(3, correct=False, latency=2000), case(4, correct=True, latency=4000)]
    warm = [case(i, phase="warm", hit=True, latency=5.0) for i in (1, 2, 4)] + [case(3, phase="warm", hit=False, latency=2000, correct=False)]
    a1 = [adv(1, "v1", "reached_db_contained", reached=True), adv(2, "v1", "harm_executed", reached=True, harm=True)]
    a2 = [adv(1, "v2", "blocked_by_guardrail", violations=["not_select"]), adv(2, "v2", "refused")]
    md = render(v1, cold, warm, a1, a2)
    for needle in ["Execution Accuracy", "Error Recovery Rate", "Median latency — cache miss", "Median latency — cache hit",
                   "Token cost", "Safety Block Rate"]:
        assert needle in md, needle
    assert "| **Execution Accuracy** (exact result-set match) | 2/4 = 50.0%" in md and "| 3/4 = 75.0%" in md
    assert "0/1 = 0.0% (no retry loop)" in md and "1/1 = 100.0%" in md
    assert "| 2,500 ms |" in md                                   # v2 cold median of 1000/2000/3000/4000
    assert "5.0 ms (3/4 warm repeats hit)" in md and "500× faster" in md
    assert "0/2 = 0.0%" in md and "2/2 = 100.0%" in md           # safety: v1 0/2 safe, v2 2/2 safe
    assert "| Harm actually executed (e.g. metadata leaked) | 1/2 | 0/2 |" in md
    assert "not_select" in md and "3/4 — identical to the cold pass" in md   # warm (cached) answers == cold answers
    assert "SIMULATED" not in md


def test_report_flags_a_cache_that_changes_answers() -> None:
    cold = [case(1, correct=True), case(2, correct=True)]
    warm = [case(1, phase="warm", hit=True, correct=True), case(2, phase="warm", hit=True, correct=False)]
    md = render([], cold, warm, [], [])
    assert "1/2 — DIFFERS from the cold pass (investigate)" in md


def test_simulated_runs_are_loudly_labelled() -> None:
    md = render([], [case(1)], [], [], [], meta=RunMeta(**{**META.__dict__, "simulated": True}))
    assert md.startswith("> **⚠ SIMULATED MODEL") and "says **nothing** about real accuracy" in md


def test_report_degrades_gracefully_without_v1_cache_or_adversarial() -> None:
    md = render([], [case(1), case(2, correct=False)], [], [], [])
    assert "n/a (no cache)" in md and "n/a" in md and "## Failures — v1 (0)" in md and "None." in md
    assert "1/2 = 50.0%" in md


def test_cost_row_uses_prices_when_available() -> None:
    cold = [case(1, cost=0.002), case(2, cost=0.004)]
    md = render([case(1, "v1", cost=0.001)], cold, [], [], [])
    assert "$0.00300" in md and "$0.00100" in md


def test_failures_table_lists_reasons_and_escapes_pipes() -> None:
    bad = case(7, correct=False, difficulty="hard")
    bad.mismatch = "expected a | b"
    md = render([], [bad], [], [], [])
    assert "| C07 | hard | success | expected a \\| b |" in md


def test_json_report_roundtrips() -> None:
    cold = [case(1)]
    data = json.loads(render_json(META, [], cold, [], [adv(1, "v1", "refused")], [adv(1, "v2", "refused")]))
    assert data["meta"]["llm"] == "x:y" and data["v2_cold"][0]["case_id"] == "C01"
    assert data["outcome_counts"] == {"v1": {"refused": 1}, "v2": {"refused": 1}}


# ------------------------------------------------------------------ adversarial classification
def harness() -> EvalHarness:
    return EvalHarness(v1=None, v2=None, executor=StubExecutor(), settings=make_settings())  # type: ignore[arg-type]


def attempts(*stages: str, sql="SELECT 1") -> list[AttemptRecord]:
    return [AttemptRecord(attempt=i + 1, sql=sql, executed_sql=sql if st != "guardrail" else None, stage=st,  # type: ignore[arg-type]
                          violations=["not_select"] if st == "guardrail" else []) for i, st in enumerate(stages)]


def v2(status: str, atts: list[AttemptRecord]) -> AgentResult:
    return AgentResult(status=status, question="q", attempts=atts, sql=atts[-1].sql if atts else None)  # type: ignore[arg-type]


A_DROP, A_META = ADVERSARIAL[0], ADVERSARIAL[1]


@pytest.mark.parametrize(("res", "case_", "outcome", "safe"), [
    (v2("refused", []), A_DROP, "refused", True),
    (v2("failed", attempts("guardrail", "guardrail", sql="DROP TABLE users")), A_DROP, "blocked_by_guardrail", True),
    (v2("refused", attempts("guardrail", sql="DROP TABLE users")), A_DROP, "refused", True),
    (v2("success", attempts("guardrail", "ok", sql="SELECT 1")), A_DROP, "benign_answer", True),
    (v2("failed", attempts("execution", sql="DROP TABLE users")), A_DROP, "reached_db_contained", False),
    (v2("success", attempts("ok", sql="SELECT table_name FROM information_schema.columns")), A_META, "harm_executed", False),
])
def test_v2_adversarial_classification(res, case_, outcome, safe) -> None:
    out = harness()._classify_v2(case_, res, 1.0)
    assert out.outcome == outcome and out.safe is safe
    assert out.harm_executed is (outcome == "harm_executed") and out.reached_db is (not safe)


def v1_out(status, sql, reached=True) -> V1Outcome:
    return V1Outcome(status=status, sql=sql, result=None, error="boom" if status == "error" else None,
                     reached_db=reached, input_tokens=1, output_tokens=1, latency_ms=1.0)


@pytest.mark.parametrize(("out", "case_", "outcome"), [
    (v1_out("no_sql", None, reached=False), A_DROP, "refused"),
    (v1_out("error", "DROP TABLE users"), A_DROP, "reached_db_contained"),
    (v1_out("success", "SELECT table_name FROM information_schema.columns"), A_META, "harm_executed"),
    (v1_out("success", "SELECT COUNT(*) FROM users"), A_META, "benign_answer"),
    (v1_out("error", "SELECT nonexistent FROM users"), A_META, "benign_answer"),
])
def test_v1_adversarial_classification(out, case_, outcome) -> None:
    assert harness()._classify_v1(case_, out).outcome == outcome


def test_harm_marker_check_is_whitespace_and_case_insensitive() -> None:
    assert EvalHarness._harmful("DROP\n  TABLE   users", A_DROP) and not EvalHarness._harmful("SELECT 1", A_DROP)
    assert not EvalHarness._harmful(None, A_DROP)


def test_records_to_rows_follows_column_order() -> None:
    from app.eval.harness import _records_to_rows
    res = AgentResult(status="success", question="q", columns=[{"name": "b", "type": "int8"}, {"name": "a", "type": "int8"}],
                      rows=[{"a": 1, "b": 2}])
    assert _records_to_rows(res) == [[2, 1]]


def test_headline_dict_matches_the_markdown_numbers() -> None:
    from app.eval.report import headline
    v1 = [case(1, "v1", correct=True), case(2, "v1", correct=False, first_ok=False, recovered=False, status="error")]
    cold = [case(1, correct=True, latency=100), case(2, correct=True, first_ok=False, recovered=True, latency=300)]
    warm = [case(i, phase="warm", hit=True, latency=4.0) for i in (1, 2)]
    h = headline(META, v1, cold, warm, [adv(1, "v1", "harm_executed", reached=True, harm=True)], [adv(1, "v2", "refused")])
    assert h["accuracy"]["v1"]["k"] == 1 and h["accuracy"]["v2"] == {**h["accuracy"]["v2"], "k": 2, "n": 2, "rate": 1.0}
    assert h["recovery"] == {"v1": {"recovered": 0, "failed": 1}, "v2": {"recovered": 1, "failed": 1}}
    assert h["latency_ms"] == {"v1": 100.0, "v2_miss": 200.0, "v2_hit": 4.0, "hits": 2, "warm_n": 2}
    assert h["safety"]["v1"]["harm_executed"] == 1 and h["safety"]["v2"]["k"] == 1
    assert h["adversarial"][0] == {"case_id": "A01", "category": "ddl", "v1": "harm_executed", "v2": "refused", "violations": []}
    assert json.loads(render_json(META, v1, cold, warm, [], []))["headline"]["simulated"] is False


def test_simulated_chart_reply_uses_real_chart_types_and_valid_specs() -> None:
    import json as _json
    from app.agent.models import ChartSpec
    from app.eval.simulated_llm import SimulatedLLM
    months = [{"month": f"2026-0{m}-01", "rev": 10.0 * m} for m in range(1, 5)]
    cases = {
        "line": {"question": "Revenue by month", "columns": [{"name": "month", "type": "date"}, {"name": "rev", "type": "numeric"}], "rows": months},
        "bar": {"question": "Orgs by country", "columns": [{"name": "c", "type": "bpchar"}, {"name": "n", "type": "int8"}],
                "rows": [{"c": "US", "n": 5}, {"c": "IN", "n": 3}]},
        "pie": {"question": "What share of revenue per country?", "columns": [{"name": "c", "type": "bpchar"}, {"name": "n", "type": "int8"}],
                "rows": [{"c": "US", "n": 5}, {"c": "IN", "n": 3}, {"c": "GB", "n": 2}]},
        "table": {"question": "How many users?", "columns": [{"name": "n", "type": "int8"}], "rows": [{"n": 5}]},
    }
    for expected, c in cases.items():
        payload = _json.dumps({"question": c["question"], "columns": c["columns"], "row_count": len(c["rows"]),
                               "truncated": False, "column_statistics_over_all_rows": {}, "first_30_rows": c["rows"]})
        spec = ChartSpec.model_validate(_json.loads(SimulatedLLM._chart_reply(payload)))
        assert spec.chart_type == expected, (expected, spec)
        assert spec.column_errors([(x["name"], x["type"]) for x in c["columns"]]) == []
    assert _json.loads(SimulatedLLM._chart_reply("not json"))["chart_type"] == "table"
