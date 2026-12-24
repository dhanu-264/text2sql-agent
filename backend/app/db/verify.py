"""Phase 1 verification:  python -m app.db.verify

Connects as the sandbox role (readonly_agent) and proves, empirically, that:
  * the 12 tables exist, are populated, and contain the required edge cases
  * the role is read-only, time-limited, and cannot reach superuser-only data
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass

import psycopg
from psycopg import errors

from app.core.config import Settings, get_settings
from app.db.connection import connect

EXPECTED_TABLES = {
    "users", "organizations", "subscriptions", "plans", "invoices", "payments", "products", "orders",
    "order_items", "support_tickets", "marketing_campaigns", "events",
}
# Minimum row counts at scale 1.0 (multiplied by SEED_SCALE).
MIN_ROWS = {
    "plans": 4, "organizations": 500, "marketing_campaigns": 30, "users": 3000, "products": 50,
    "subscriptions": 500, "invoices": 1500, "payments": 1500, "orders": 4000, "order_items": 8000,
    "support_tickets": 3000, "events": 40000,
}
# Edge cases the evaluation harness relies on: (label, SQL returning a count that must be > 0)
EDGE_CASES = (
    ("NULL users.last_login_at", "SELECT count(*) FROM users WHERE last_login_at IS NULL"),
    ("NULL support_tickets.csat_score", "SELECT count(*) FROM support_tickets WHERE csat_score IS NULL"),
    ("NULL support_tickets.first_response_at", "SELECT count(*) FROM support_tickets WHERE first_response_at IS NULL"),
    ("NULL orders.user_id (guest checkout)", "SELECT count(*) FROM orders WHERE user_id IS NULL"),
    ("NULL events.user_id (anonymous)", "SELECT count(*) FROM events WHERE user_id IS NULL"),
    ("NULL marketing_campaigns.end_date", "SELECT count(*) FROM marketing_campaigns WHERE end_date IS NULL"),
    ("churned organizations", "SELECT count(*) FROM organizations WHERE churned_at IS NOT NULL"),
    ("refunded / partially refunded payments", "SELECT count(*) FROM payments WHERE refunded_amount_cents > 0"),
    ("failed payments", "SELECT count(*) FROM payments WHERE status = 'failed'"),
    ("refunded orders", "SELECT count(*) FROM orders WHERE status = 'refunded'"),
    ("uncollectible / open invoices", "SELECT count(*) FROM invoices WHERE status IN ('open','uncollectible')"),
    ("upgraded subscriptions", "SELECT count(*) FROM subscriptions WHERE cancel_reason = 'upgraded'"),
)
MONTH_SPANS = (("orders", "ordered_at"), ("invoices", "issued_at"), ("support_tickets", "created_at"), ("events", "occurred_at"))


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def _scalar(conn: psycopg.Connection, query: str) -> int | str:
    row = conn.execute(query).fetchone()
    assert row is not None
    return row[0]


def _data_checks(conn: psycopg.Connection, scale: float) -> list[Check]:
    checks: list[Check] = []
    tables = {r[0] for r in conn.execute(
        "SELECT table_name::text FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")}
    checks.append(Check("12 tables visible to readonly_agent", tables == EXPECTED_TABLES,
                        f"missing={sorted(EXPECTED_TABLES - tables)} extra={sorted(tables - EXPECTED_TABLES)}"))
    fks = int(_scalar(conn, "SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND connamespace = 'public'::regnamespace"))
    checks.append(Check("foreign keys defined (>= 16)", fks >= 16, f"{fks} FK constraints"))
    vec = _scalar(conn, "SELECT count(*) FROM pg_extension WHERE extname = 'vector'")
    checks.append(Check("pgvector extension installed", vec == 1, f"count={vec}"))
    for table, minimum in MIN_ROWS.items():
        needed = max(1, int(minimum * min(scale, 1.0) * 0.9)) if table != "plans" else minimum
        n = int(_scalar(conn, f"SELECT count(*) FROM {table}"))
        checks.append(Check(f"{table} rows >= {needed}", n >= needed, f"{n} rows"))
    for table, column in MONTH_SPANS:
        months = int(_scalar(conn, f"SELECT count(DISTINCT date_trunc('month', {column})) FROM {table}"))
        checks.append(Check(f"{table}.{column} spans >= 12 months", months >= 12, f"{months} distinct months"))
    for label, query in EDGE_CASES:
        n = int(_scalar(conn, query))
        checks.append(Check(f"edge case: {label}", n > 0, f"{n} rows"))
    return checks


def _expect_denied(conn: psycopg.Connection, label: str, statement: str) -> Check:
    try:
        conn.execute(statement)  # type: ignore[arg-type]
    except (errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction) as exc:
        return Check(label, True, type(exc).__name__)
    except psycopg.Error as exc:
        return Check(label, False, f"unexpected {type(exc).__name__}: {exc}".splitlines()[0])
    return Check(label, False, "statement SUCCEEDED (should be denied)")


def _sandbox_checks(settings: Settings) -> list[Check]:
    checks: list[Check] = []
    with connect(settings, "readonly", autocommit=True) as conn:
        timeout = str(_scalar(conn, "SELECT current_setting('statement_timeout')"))
        checks.append(Check("statement_timeout = 5s", timeout == "5s", timeout))
        ro = str(_scalar(conn, "SELECT current_setting('default_transaction_read_only')"))
        checks.append(Check("default_transaction_read_only = on", ro == "on", ro))
        checks.append(_expect_denied(conn, "INSERT denied", "INSERT INTO plans (name, tier, price_per_seat_monthly_cents, "
                                     "price_per_seat_annual_cents, seat_limit, created_at) VALUES ('x',0,0,0,1,now())"))
        checks.append(_expect_denied(conn, "UPDATE denied", "UPDATE users SET is_active = false"))
        checks.append(_expect_denied(conn, "DELETE denied", "DELETE FROM events"))
        checks.append(_expect_denied(conn, "TRUNCATE denied", "TRUNCATE events"))
        checks.append(_expect_denied(conn, "DROP TABLE denied", "DROP TABLE users"))
        checks.append(_expect_denied(conn, "CREATE TABLE denied", "CREATE TABLE public.evil (id int)"))
        checks.append(_expect_denied(conn, "CREATE TEMP TABLE denied", "CREATE TEMP TABLE evil (id int)"))
        checks.append(_expect_denied(conn, "pg_shadow denied", "SELECT * FROM pg_shadow"))
        checks.append(_expect_denied(conn, "pg_authid denied", "SELECT * FROM pg_authid"))
        checks.append(_expect_denied(conn, "pg_read_file denied", "SELECT pg_read_file('/etc/passwd')"))
        checks.append(_expect_denied(conn, "COPY ... TO PROGRAM denied", "COPY users TO PROGRAM 'id'"))
        checks.append(_expect_denied(conn, "CREATE ROLE denied", "CREATE ROLE intruder LOGIN"))

        started = time.perf_counter()
        try:
            conn.execute("SELECT pg_sleep(8)")
            checks.append(Check("statement_timeout kills pg_sleep(8)", False, "query ran to completion"))
        except errors.QueryCanceled:
            elapsed = time.perf_counter() - started
            checks.append(Check("statement_timeout kills pg_sleep(8)", 4.5 <= elapsed <= 6.5, f"cancelled after {elapsed:.2f}s"))

    # Client-side escalation attempt: turn read-only off, then try to write anyway.
    with connect(settings, "readonly", autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = off")
        checks.append(_expect_denied(conn, "write denied even after SET read_only=off", "UPDATE users SET is_active = false"))
    return checks


def main() -> int:
    settings = get_settings()
    checks: list[Check] = []
    try:
        with connect(settings, "readonly", autocommit=True) as conn:
            checks.extend(_data_checks(conn, settings.seed_scale))
        checks.extend(_sandbox_checks(settings))
    except psycopg.OperationalError as exc:
        print(f"Cannot connect to PostgreSQL: {exc}", file=sys.stderr)
        return 2

    width = max(len(c.name) for c in checks)
    for c in checks:
        print(f"[{'PASS' if c.ok else 'FAIL'}] {c.name.ljust(width)}  {c.detail}")
    failed = [c for c in checks if not c.ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
