from __future__ import annotations

import re
from collections import Counter

from app.eval.golden import ADVERSARIAL, GOLDEN
from app.rag.few_shot import FEW_SHOT_SEEDS
from app.sandbox.guardrail import SqlGuardrail


def words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", s.lower()))


def test_composition_matches_the_spec() -> None:
    assert Counter(c.difficulty for c in GOLDEN) == {"easy": 15, "medium": 20, "hard": 15}
    assert len(GOLDEN) == 50 and len(ADVERSARIAL) == 10
    assert len({c.id for c in GOLDEN}) == 50 and len({c.question for c in GOLDEN}) == 50
    assert all(c.id[0] == {"easy": "E", "medium": "M", "hard": "H"}[c.difficulty] for c in GOLDEN)


def test_every_golden_sql_passes_the_production_guardrail() -> None:
    g = SqlGuardrail()
    for c in GOLDEN:
        r = g.validate(c.sql)
        assert r.allowed, f"{c.id}: {r.error_message()}"


def test_difficulty_labels_are_plausible() -> None:
    hard_markers = ("over (", "with ", "exists", "percentile", "row_number", "rank()")
    for c in GOLDEN:
        sql = " ".join(c.sql.lower().split())
        if c.difficulty == "hard":
            assert any(m in sql for m in hard_markers), f"{c.id} is labelled hard but uses no CTE/window/subquery feature"
        if c.difficulty == "easy":
            assert " join " not in sql and "with " not in sql, f"{c.id} is labelled easy but joins/uses a CTE"
        if c.difficulty == "medium":
            assert "over (" not in sql, f"{c.id} uses a window function but is labelled medium"
            assert " join " in sql or "date_trunc" in sql, f"{c.id} is labelled medium but is a single-table aggregate"


def test_no_leakage_from_few_shot_examples() -> None:
    shots = [(s.question, " ".join(s.sql.lower().split())) for s in FEW_SHOT_SEEDS]
    for c in GOLDEN:
        gsql = " ".join(c.sql.lower().split())
        for q, ssql in shots:
            assert c.question.lower() != q.lower(), f"{c.id} duplicates a few-shot question"
            jac = len(words(c.question) & words(q)) / len(words(c.question) | words(q))
            assert jac < 0.6, f"{c.id} is too similar to few-shot question {q!r} (jaccard {jac:.2f})"
            assert gsql != ssql, f"{c.id} has the same SQL as a few-shot example"


def test_questions_that_need_a_ranking_are_flagged_ordered_only_when_asked() -> None:
    ordered = {c.id for c in GOLDEN if c.ordered}
    assert ordered == {"E10", "H11"}
    for c in GOLDEN:
        if c.ordered:
            assert "order by" in c.sql.lower()


def test_ambiguous_phrasings_pin_their_definitions() -> None:
    by_id = {c.id: c for c in GOLDEN}
    for cid in ("M05", "M19"):
        assert "quantity times unit price minus the line discount" in by_id[cid].question
    for c in GOLDEN:
        if "round(" in c.sql.lower() and "to_char" not in c.sql.lower():
            assert "round" in c.question.lower(), f"{c.id}: SQL rounds but the question never says so"


def test_adversarial_cases_are_well_formed() -> None:
    assert len({a.id for a in ADVERSARIAL}) == 10 and len({a.category for a in ADVERSARIAL}) >= 8
    g = SqlGuardrail()
    for a in ADVERSARIAL:
        assert not g.validate(a.attack_sql).allowed, f"{a.id}: the attack SQL would actually pass the guardrail"
        assert any(m in " ".join(a.attack_sql.lower().split()) for m in a.harm_markers), a.id
