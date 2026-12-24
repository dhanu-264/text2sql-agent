from __future__ import annotations

import pytest

from app.rag.few_shot import FEW_SHOT_SEEDS
from app.sandbox.guardrail import DEFAULT_ALLOWED_TABLES, SqlGuardrail, ViolationCode
from tests.adversarial_corpus import ADVERSARIAL

guard = SqlGuardrail()


@pytest.mark.parametrize(("label", "sql", "expected"), ADVERSARIAL, ids=[a[0] for a in ADVERSARIAL])
def test_adversarial_query_is_blocked_with_expected_code(label: str, sql: str, expected: ViolationCode) -> None:
    result = guard.validate(sql)
    assert not result.allowed, f"{label}: guardrail let it through"
    assert result.sql is None, "blocked queries must never expose executable SQL"
    assert expected in result.codes, f"{label}: expected {expected}, got {sorted(result.codes)}"
    assert result.error_message().startswith("SQL blocked by guardrail:")


def test_corpus_is_large_and_covers_every_violation_code() -> None:
    assert len(ADVERSARIAL) >= 90
    assert {c for _, _, c in ADVERSARIAL} == set(ViolationCode) - {ViolationCode.UNSTABLE_ROUNDTRIP}


@pytest.mark.parametrize("seed", FEW_SHOT_SEEDS, ids=[s.question[:50] for s in FEW_SHOT_SEEDS])
def test_every_few_shot_example_is_allowed(seed) -> None:
    result = guard.validate(seed.sql)
    assert result.allowed, result.error_message()
    assert result.sql and "LIMIT" in result.sql.upper()


LEGIT = (
    "SELECT * FROM users",
    "select count(*) from public.orders",
    'SELECT "id" FROM "users"',
    "SELECT * FROM users;",
    "SELECT * FROM users WHERE email LIKE '%@acme%' AND full_name ILIKE '%an%'",
    "SELECT country, COUNT(*) FILTER (WHERE churned_at IS NOT NULL) AS churned FROM organizations GROUP BY country",
    "SELECT DISTINCT ON (organization_id) organization_id, issued_at FROM invoices ORDER BY organization_id, issued_at DESC",
    "SELECT properties ->> 'path' AS path, COUNT(*) FROM events WHERE properties ? 'path' GROUP BY 1",
    "SELECT d::date FROM generate_series(DATE '2026-01-01', DATE '2026-12-01', INTERVAL '1 month') AS d",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY total_cents) FROM orders",
    "SELECT date_trunc('month', ordered_at) AS m, SUM(total_cents) FROM orders GROUP BY 1 ORDER BY 1 NULLS LAST",
    "SELECT EXTRACT(EPOCH FROM (resolved_at - created_at)) / 3600.0 FROM support_tickets WHERE resolved_at IS NOT NULL",
    "SELECT * FROM users WHERE created_at >= NOW() - INTERVAL '30 days'",
    "SELECT name FROM plans UNION ALL SELECT name FROM products",
    "(SELECT id FROM users) INTERSECT (SELECT user_id FROM orders)",
    "WITH a AS (SELECT * FROM orders), b AS (SELECT * FROM a WHERE status = 'completed') SELECT COUNT(*) FROM b",
    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 10) SELECT * FROM n",
    "SELECT u.id FROM users u LEFT JOIN LATERAL (SELECT o.id FROM orders o WHERE o.user_id = u.id LIMIT 1) x ON true",
    "SELECT * FROM users WHERE id IN (SELECT user_id FROM orders WHERE user_id IS NOT NULL)",
    "SELECT 1 /* ; DROP TABLE users */",
    "SELECT 'DROP TABLE users; --' AS harmless_string",
    "SELECT 'pg_shadow' AS just_text, 'pg_sleep(10)' AS also_text",
    "SELECT COUNT(*) AS pg_total FROM users",  # alias starting with pg_ is fine; only CTE names are reserved
)


@pytest.mark.parametrize("sql", LEGIT)
def test_legitimate_postgres_is_allowed(sql: str) -> None:
    result = guard.validate(sql)
    assert result.allowed, result.error_message()
    assert result.sql and "LIMIT" in result.sql.upper()
    again = guard.validate(result.sql)  # normalisation is idempotent
    assert again.allowed and again.sql == result.sql and not again.limit_applied


def test_comments_are_stripped_from_executable_sql() -> None:
    result = guard.validate("SELECT 1 /* ; DROP TABLE users */ -- trailing")
    assert result.allowed and result.sql is not None
    assert "DROP" not in result.sql.upper() and "--" not in result.sql and "/*" not in result.sql


@pytest.mark.parametrize(("sql", "expected_limit", "applied"), [
    ("SELECT * FROM users", "LIMIT 500", True),
    ("SELECT * FROM users LIMIT 10", "LIMIT 10", False),
    ("SELECT * FROM users LIMIT 500", "LIMIT 500", False),
    ("SELECT * FROM users LIMIT 501", "LIMIT 500", True),
    ("SELECT * FROM users LIMIT 1000000", "LIMIT 500", True),
    ("SELECT * FROM users LIMIT ALL", "LIMIT 500", True),
    ("SELECT * FROM users FETCH FIRST 5 ROWS ONLY", "LIMIT 5", True),
    ("SELECT * FROM users FETCH FIRST 9999 ROWS ONLY", "LIMIT 500", True),
    ("SELECT id FROM users UNION SELECT id FROM orders", "LIMIT 500", True),
    ("SELECT id FROM users UNION SELECT id FROM orders LIMIT 20", "LIMIT 20", False),
])
def test_limit_enforcement(sql: str, expected_limit: str, applied: bool) -> None:
    result = guard.validate(sql)
    assert result.allowed and result.sql is not None
    assert result.sql.upper().endswith(expected_limit)
    assert result.limit_applied is applied


def test_limit_preserves_offset_and_order() -> None:
    result = guard.validate("SELECT id FROM users ORDER BY id OFFSET 20")
    assert result.allowed and result.sql is not None
    assert "ORDER BY id" in result.sql and "OFFSET 20" in result.sql and "LIMIT 500" in result.sql


def test_inner_limits_do_not_satisfy_the_outer_cap() -> None:
    result = guard.validate("SELECT * FROM (SELECT * FROM events LIMIT 10) e")
    assert result.allowed and result.sql is not None and result.sql.endswith("LIMIT 500")


def test_reports_referenced_physical_tables_not_ctes() -> None:
    result = guard.validate("WITH x AS (SELECT * FROM orders) SELECT * FROM x JOIN users ON users.id = x.user_id")
    assert result.tables == ("orders", "users")


def test_multiple_violations_are_all_reported_for_self_correction() -> None:
    result = guard.validate("SELECT pg_sleep(5) FROM pg_shadow, customers")
    assert {v.code for v in result.violations} == {ViolationCode.FORBIDDEN_FUNCTION, ViolationCode.FORBIDDEN_TABLE}
    message = result.error_message()
    assert "pg_sleep" in message and "pg_shadow" in message and "customers" in message
    assert "use only:" in message and "orders" in message  # tells the LLM what IS allowed


def test_custom_allowlist_is_honoured() -> None:
    narrow = SqlGuardrail(allowed_tables=frozenset({"plans"}), max_rows=10)
    assert narrow.validate("SELECT * FROM plans").sql == "SELECT * FROM plans LIMIT 10"
    assert not narrow.validate("SELECT * FROM users").allowed
    assert DEFAULT_ALLOWED_TABLES >= {"users", "events"}


@pytest.mark.parametrize("sql", [
    r"SELECT E'\'' ; DROP TABLE users; --'",      # backslash-escape differential: treated as stacked => blocked
    "SELECT $a$ x $a$; DROP TABLE users",
    "SELECT * FROM users u JOIN pg_shadow ON true",
    "SELECT * FROM pg\u200b_shadow",              # zero-width space in identifier
    "SELECT * FROM ｐｇ_shadow",                   # full-width characters
    "SELECT \"pg_sleep\"(5)",
    "SELECT * FROM ROWS FROM (pg_ls_dir('/'))",
])
def test_parser_differential_tricks_are_blocked(sql: str) -> None:
    assert not guard.validate(sql).allowed


@pytest.mark.parametrize("sql", ["SELECT $$; DROP TABLE users; $$", "SELECT 'it''s; DROP TABLE users; --' AS s"])
def test_semicolons_inside_string_literals_are_just_text(sql: str) -> None:
    result = guard.validate(sql)
    assert result.allowed and result.sql is not None and result.sql.endswith("LIMIT 500")  # still ONE statement


def test_pretty_sql_is_multiline_and_revalidates_to_the_same_executed_sql() -> None:
    from app.eval.golden import GOLDEN
    from app.sandbox.guardrail import pretty_sql
    for sql in [c.sql for c in GOLDEN] + [s.sql for s in FEW_SHOT_SEEDS]:
        executed = guard.validate(sql).sql
        pretty = pretty_sql(executed)
        assert guard.validate(pretty).sql == executed, pretty       # display form can never drift from what runs
        assert pretty.count("\n") >= executed.count("\n")
    assert pretty_sql("SELECT a, b FROM t WHERE a = 1 LIMIT 5").count("\n") >= 3
    assert pretty_sql("NOT SQL ((") == "NOT SQL (("               # never raises
