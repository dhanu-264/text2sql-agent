from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from app.eval.compare import compare_results, median, normalize_value, wilson_interval


def ok(a, b, **kw) -> bool:
    return compare_results(a, b, **kw).match


def test_identical_and_empty() -> None:
    assert ok([(1, "a")], [(1, "a")]) and ok([], [])


def test_numeric_equivalence_across_types() -> None:
    assert ok([(5,)], [(5.0,)]) and ok([(Decimal("5.00"),)], [(5,)]) and ok([(Decimal("12.3456"),)], [(12.35,)])
    assert ok([(0.0,)], [(-0.0,)])
    assert not ok([(12.34,)], [(12.4,)]) and not ok([(5,)], [(6,)])


def test_null_is_not_zero_or_empty_string() -> None:
    assert ok([(None,)], [(None,)])
    assert not ok([(None,)], [(0,)]) and not ok([(None,)], [("",)]) and not ok([(0,)], [(None,)])
    assert ok([(float("nan"),)], [(None,)])  # NaN/inf are treated as NULL


def test_bool_stays_distinct_from_numbers() -> None:
    assert not ok([(True,)], [(1,)]) and ok([(True,)], [(True,)])


def test_dates_and_timestamps() -> None:
    d = dt.date(2026, 1, 1)
    assert ok([(d,)], [("2026-01-01",)])                               # JSON-safe rows vs native
    ts_utc = dt.datetime(2026, 1, 1, 12, tzinfo=dt.timezone.utc)
    ts_plus2 = dt.datetime(2026, 1, 1, 14, tzinfo=dt.timezone(dt.timedelta(hours=2)))
    assert ok([(ts_utc,)], [(ts_plus2,)])                              # same instant, different offset
    assert not ok([(d,)], [(dt.date(2026, 1, 2),)]) and not ok([(d,)], [(ts_utc,)])


def test_column_names_do_not_exist_and_column_order_is_ignored() -> None:
    assert ok([("US", 244), ("IN", 69)], [(244, "US"), (69, "IN")])
    assert ok([("US", 244), ("IN", 69)], [(69, "IN"), (244, "US")])    # row order ignored by default


def test_row_order_matters_only_when_ordered() -> None:
    a, b = [("Free",), ("Starter",)], [("Starter",), ("Free",)]
    assert ok(a, b) and not ok(a, b, ordered=True) and ok(a, a, ordered=True)
    assert "order matters" in compare_results(a, b, ordered=True).reason


def test_row_multiplicity_is_respected() -> None:
    assert not ok([(1,), (1,), (2,)], [(1,), (2,), (2,)])
    assert not ok([(1,), (1,)], [(1,)])


@pytest.mark.parametrize(("exp", "act", "needle"), [
    ([(1,), (2,)], [(1,)], "row count differs"),
    ([(1, 2)], [(1, 2, 3)], "column count differs"),
    ([(1,), (2,)], [(1,), (3,)], "missing"),
])
def test_mismatch_reasons_are_informative(exp, act, needle) -> None:
    c = compare_results(exp, act)
    assert not c.match and needle in c.reason


def test_extra_column_is_a_mismatch() -> None:
    assert not ok([("US", 244)], [("US", 244, "extra")])


def test_value_swapped_between_rows_is_a_mismatch() -> None:
    assert not ok([("US", 244), ("IN", 69)], [("US", 69), ("IN", 244)])


def test_wilson_interval_known_values() -> None:
    lo, hi = wilson_interval(40, 50)
    assert lo == pytest.approx(0.6696, abs=1e-3) and hi == pytest.approx(0.8875, abs=1e-3)
    assert wilson_interval(0, 0) == (0.0, 0.0)
    lo, hi = wilson_interval(50, 50)
    assert hi == 1.0 and lo == pytest.approx(0.9287, abs=1e-3)
    assert wilson_interval(0, 10)[0] == 0.0


def test_median() -> None:
    assert median([]) is None and median([3]) == 3 and median([1, 9, 2]) == 2 and median([1, 2, 3, 10]) == 2.5


def test_normalize_value_misc() -> None:
    assert normalize_value(None) == normalize_value(float("inf")) and normalize_value(Decimal("1.005")) in (1.0, 1.01)
    assert normalize_value("US") == "US" and normalize_value(b"x") == "b'x'"
