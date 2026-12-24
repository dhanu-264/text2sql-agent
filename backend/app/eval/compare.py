"""Result-set comparison ("execution accuracy") and small statistics helpers.

Two result sets match when they contain the same multiset of rows. Deliberately ignored, because they do not
change the answer: column names/aliases, column ORDER, and (unless `ordered`) row order. Values are normalised:
  * numbers compare after rounding to 2 decimals (5 == 5.0 == Decimal('5.00'); 12.345 ~ 12.35)
  * dates / timestamps compare as ISO strings (timestamps converted to UTC)
  * NULL only equals NULL, booleans stay distinct from numbers
Deliberately NOT ignored: a different number of rows or columns, different values, NULL vs 0.
"""
from __future__ import annotations

import datetime as dt
import decimal
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

NULL = "\u2205NULL"


def normalize_value(v: Any) -> Any:
    if v is None:
        return NULL
    if isinstance(v, bool):
        return f"bool:{v}"
    if isinstance(v, (int, float, decimal.Decimal)):
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return NULL
        return round(f, 2) + 0.0  # "+ 0.0" folds -0.0 into 0.0
    if isinstance(v, dt.datetime):
        return (v.astimezone(dt.timezone.utc) if v.tzinfo else v).isoformat()
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, str):
        # AgentResult rows are JSON-safe: numbers that were Decimal arrive as float/int already; strings stay strings.
        return v
    return str(v)


def _row_key(row: Sequence[Any]) -> tuple[str, ...]:
    """Column-order-insensitive canonical form of one row."""
    return tuple(sorted(repr(normalize_value(v)) for v in row))


@dataclass(frozen=True)
class Comparison:
    match: bool
    reason: str | None = None   # human-readable first difference


def compare_results(expected: Sequence[Sequence[Any]], actual: Sequence[Sequence[Any]], *, ordered: bool = False) -> Comparison:
    if len(expected) != len(actual):
        return Comparison(False, f"row count differs: expected {len(expected)}, got {len(actual)}")
    exp_w = {len(r) for r in expected}
    act_w = {len(r) for r in actual}
    if exp_w != act_w and expected and actual:
        return Comparison(False, f"column count differs: expected {sorted(exp_w)}, got {sorted(act_w)}")
    exp_keys, act_keys = [_row_key(r) for r in expected], [_row_key(r) for r in actual]
    if ordered:
        for i, (e, a) in enumerate(zip(exp_keys, act_keys)):
            if e != a:
                return Comparison(False, f"row {i} differs (order matters): expected {list(expected[i])!r}, got {list(actual[i])!r}")
        return Comparison(True)
    if Counter(exp_keys) == Counter(act_keys):
        return Comparison(True)
    missing = Counter(exp_keys) - Counter(act_keys)
    extra = Counter(act_keys) - Counter(exp_keys)
    example = next(iter(missing), None)
    shown = next((list(r) for r in expected if _row_key(r) == example), None)
    return Comparison(False, f"{sum(missing.values())} expected row(s) missing / {sum(extra.values())} unexpected row(s); "
                             f"e.g. missing {shown!r}")


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion (honest uncertainty for n=50)."""
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2
