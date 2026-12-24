"""Pure-Python tests for the synthetic data generator (no database required)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pytest

from app.db.generators import COLUMNS, INSERT_ORDER, Dataset, build_dataset

END = date(2026, 11, 30)
END_TS = datetime.combine(END, time(23, 59, 59), tzinfo=timezone.utc)
START_TS = datetime.combine(END - timedelta(days=364), time(0, 0, 0), tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def ds() -> Dataset:
    return build_dataset(seed=7, end_date=END, scale=1.0)


def col(ds: Dataset, table: str, column: str) -> list:
    i = COLUMNS[table].index(column)
    return [r[i] for r in ds.table(table).rows]


def test_deterministic_and_seed_sensitive() -> None:
    a = build_dataset(seed=3, end_date=END, scale=0.1).digest()
    assert a == build_dataset(seed=3, end_date=END, scale=0.1).digest()
    assert a != build_dataset(seed=4, end_date=END, scale=0.1).digest()


def test_all_twelve_tables_in_fk_order(ds: Dataset) -> None:
    assert [t.name for t in ds.tables] == list(INSERT_ORDER)
    assert len(ds.tables) == 12
    for t in ds.tables:
        assert t.rows and all(len(r) == len(t.columns) for r in t.rows)


def test_ids_are_unique_and_sequential(ds: Dataset) -> None:
    for t in ds.tables:
        ids = col(ds, t.name, "id")
        assert ids == list(range(1, len(ids) + 1)), t.name


@pytest.mark.parametrize(
    ("table", "column", "parent", "nullable"),
    [
        ("users", "organization_id", "organizations", False),
        ("users", "acquisition_campaign_id", "marketing_campaigns", True),
        ("subscriptions", "organization_id", "organizations", False),
        ("subscriptions", "plan_id", "plans", False),
        ("invoices", "subscription_id", "subscriptions", False),
        ("invoices", "organization_id", "organizations", False),
        ("payments", "invoice_id", "invoices", False),
        ("orders", "organization_id", "organizations", False),
        ("orders", "user_id", "users", True),
        ("orders", "campaign_id", "marketing_campaigns", True),
        ("order_items", "order_id", "orders", False),
        ("order_items", "product_id", "products", False),
        ("support_tickets", "organization_id", "organizations", False),
        ("support_tickets", "user_id", "users", True),
        ("events", "user_id", "users", True),
        ("events", "organization_id", "organizations", True),
    ],
)
def test_foreign_keys_resolve(ds: Dataset, table: str, column: str, parent: str, nullable: bool) -> None:
    parent_ids = set(col(ds, parent, "id"))
    values = col(ds, table, column)
    if not nullable:
        assert None not in values
    assert {v for v in values if v is not None} <= parent_ids


def test_check_constraint_equivalents(ds: Dataset) -> None:
    for status, ended in zip(col(ds, "subscriptions", "status"), col(ds, "subscriptions", "ended_at")):
        assert (status == "canceled") == (ended is not None)
    for status, paid in zip(col(ds, "invoices", "status"), col(ds, "invoices", "paid_at")):
        assert (status == "paid") == (paid is not None)
    pay = ds.table("payments")
    i = {c: n for n, c in enumerate(pay.columns)}
    for r in pay.rows:
        assert 0 <= r[i["refunded_amount_cents"]] <= r[i["amount_cents"]]
        assert (r[i["status"]] in ("refunded", "partially_refunded")) == (r[i["refunded_at"]] is not None)
        assert (r[i["status"]] == "failed") == (r[i["failure_code"]] is not None)
    for status, res in zip(col(ds, "support_tickets", "status"), col(ds, "support_tickets", "resolved_at")):
        assert (status in ("resolved", "closed")) == (res is not None)
    o = ds.table("orders")
    j = {c: n for n, c in enumerate(o.columns)}
    for r in o.rows:
        assert r[j["total_cents"]] == r[j["subtotal_cents"]] - r[j["discount_cents"]]
        assert (r[j["status"]] == "refunded") == (r[j["refunded_at"]] is not None)


def test_order_totals_match_line_items(ds: Dataset) -> None:
    sums: dict[int, int] = {}
    for _, order_id, _, qty, unit, disc in ds.table("order_items").rows:
        sums[order_id] = sums.get(order_id, 0) + qty * unit - disc
    for oid, subtotal in zip(col(ds, "orders", "id"), col(ds, "orders", "subtotal_cents")):
        assert sums[oid] == subtotal


def test_timestamps_inside_window(ds: Dataset) -> None:
    for table, column in (("orders", "ordered_at"), ("invoices", "issued_at"), ("support_tickets", "created_at"),
                          ("events", "occurred_at")):
        values = col(ds, table, column)
        assert min(values) >= START_TS and max(values) <= END_TS, table
    for table, column in (("payments", "processed_at"), ("payments", "refunded_at"), ("orders", "refunded_at"),
                          ("support_tickets", "resolved_at")):
        assert max(v for v in col(ds, table, column) if v is not None) <= END_TS, (table, column)


def test_edge_cases_present(ds: Dataset) -> None:
    assert any(v is None for v in col(ds, "users", "last_login_at"))
    assert any(v is None for v in col(ds, "support_tickets", "csat_score"))
    assert any(v is None for v in col(ds, "orders", "user_id"))
    assert any(v is None for v in col(ds, "events", "user_id"))
    assert any(v is None for v in col(ds, "marketing_campaigns", "end_date"))
    assert any(v > 0 for v in col(ds, "payments", "refunded_amount_cents"))
    assert "refunded" in col(ds, "orders", "status")
    assert "failed" in col(ds, "payments", "status")
    assert any(v is not None for v in col(ds, "organizations", "churned_at"))


def test_realistic_volume(ds: Dataset) -> None:
    counts = ds.counts()
    assert counts["users"] >= 3000 and counts["orders"] >= 4000 and counts["events"] >= 40000
    assert len(set(col(ds, "users", "email"))) == counts["users"]
