from __future__ import annotations

from app.rag.few_shot import FEW_SHOT_SEEDS
from app.rag.introspect import ColumnInfo, TableInfo
from app.rag.retriever import plan_expansion


def test_plan_expansion_adds_fk_parents_in_order_and_respects_cap() -> None:
    semantic = [("invoices", ["subscriptions", "organizations"]), ("plans", [])]
    assert plan_expansion(semantic, 5) == ["subscriptions", "organizations"]
    assert plan_expansion(semantic, 3) == ["subscriptions"]          # cap = 3 total tables
    assert plan_expansion(semantic, 2) == []                          # already at cap


def test_plan_expansion_skips_tables_already_selected() -> None:
    assert plan_expansion([("orders", ["organizations"]), ("organizations", [])], 5) == []


def test_table_render_includes_pk_fk_enum_and_comments() -> None:
    t = TableInfo("users", "People in an org", (
        ColumnInfo("id", "bigint", True, None, is_pk=True),
        ColumnInfo("organization_id", "bigint", True, None, fk="organizations.id"),
        ColumnInfo("role", "text", True, "access level", allowed=("admin", "member")),
        ColumnInfo("created_at", "timestamp with time zone", True, None),
        ColumnInfo("last_login_at", "timestamp with time zone", False, None),
    ))
    text = t.render()
    assert text.splitlines()[0] == "TABLE users -- People in an org"
    assert "id bigint PK" in text
    assert "organization_id bigint NOT NULL -> organizations.id" in text
    assert "role text NOT NULL [admin|member] -- access level" in text
    assert "last_login_at timestamptz" in text and "last_login_at timestamptz NOT NULL" not in text
    assert t.referenced_tables == ("organizations",)


def test_few_shot_seed_hygiene() -> None:
    questions = [s.question for s in FEW_SHOT_SEEDS]
    assert len(set(questions)) == len(questions) >= 20
    assert {s.difficulty for s in FEW_SHOT_SEEDS} == {"easy", "medium", "hard"}
    for s in FEW_SHOT_SEEDS:
        assert s.sql.lstrip().upper().startswith(("SELECT", "WITH")), s.question
        assert ";" not in s.sql, s.question
