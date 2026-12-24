from __future__ import annotations

import datetime as dt
import decimal
import uuid

import psycopg
import pytest
from psycopg import errors

from app.sandbox.executor import ColumnMeta, ExecutionError, ExecutionResult, to_jsonable


@pytest.mark.parametrize(("sqlstate", "kind"), [
    ("42601", "syntax"), ("42P01", "undefined_table"), ("42703", "undefined_column"), ("42883", "undefined_function"),
    ("42702", "ambiguous_column"), ("42804", "type_mismatch"), ("57014", "timeout"), ("42501", "permission"),
    ("25006", "permission"), ("22012", "data"), ("22P02", "data"), ("08006", "connection"), ("53300", "connection"),
    ("23505", "other"),
])
def test_sqlstate_classification(sqlstate: str, kind: str) -> None:
    exc = errors.lookup(sqlstate)("boom")
    assert ExecutionError.from_psycopg(exc).kind == kind


def test_timeout_and_permission_messages_do_not_leak_details() -> None:
    assert "statement timeout" in ExecutionError.from_psycopg(errors.QueryCanceled("canceling statement")).message
    msg = ExecutionError.from_psycopg(errors.InsufficientPrivilege('permission denied for table pg_authid')).message
    assert "pg_authid" not in msg and "read-only" in msg


def test_connection_failure_without_sqlstate_is_classified() -> None:
    assert ExecutionError.from_psycopg(psycopg.OperationalError("server closed the connection")).kind == "connection"


def test_to_jsonable_handles_postgres_types() -> None:
    assert to_jsonable(decimal.Decimal("12.50")) == 12.5
    assert to_jsonable(decimal.Decimal("7.00")) == 7 and isinstance(to_jsonable(decimal.Decimal("7.00")), int)
    assert to_jsonable(decimal.Decimal("NaN")) is None and to_jsonable(float("inf")) is None
    assert to_jsonable(dt.date(2026, 1, 2)) == "2026-01-02"
    assert to_jsonable(dt.datetime(2026, 1, 2, 3, 4, tzinfo=dt.timezone.utc)) == "2026-01-02T03:04:00+00:00"
    assert to_jsonable(dt.timedelta(hours=1)) == 3600.0
    assert to_jsonable(uuid.UUID(int=1)) == "00000000-0000-0000-0000-000000000001"
    assert to_jsonable({"a": [decimal.Decimal("1.5"), None, b"hi"]}) == {"a": [1.5, None, "aGk="]}


def test_result_records_and_names() -> None:
    res = ExecutionResult([ColumnMeta("month", "date"), ColumnMeta("revenue", "numeric")],
                          [(dt.date(2026, 1, 1), decimal.Decimal("10.25"))], False, 1.0)
    assert res.row_count == 1 and res.column_names == ["month", "revenue"]
    assert res.to_records() == [{"month": "2026-01-01", "revenue": 10.25}]
