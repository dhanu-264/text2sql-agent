"""Chart-spec node logic: LLM proposal -> Pydantic validation -> column check -> one repair -> heuristic fallback."""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from app.agent.models import NUMERIC_TYPES, TEMPORAL_TYPES, ChartSpec, LLMCall, TokenUsage
from app.llm.base import LLMProvider
from app.sandbox.executor import ExecutionResult, to_jsonable

SAMPLE_ROWS = 30

CHART_SYSTEM = """You turn a SQL result into a chart specification for an executive dashboard.
Return ONLY a JSON object with these keys:
  "chart_type": "bar" | "line" | "pie" | "table"
  "title": short descriptive title (max 80 chars)
  "x_key": the result column for the x axis / pie labels (null for table)
  "y_keys": list of NUMERIC result columns to plot (empty for table)
  "insight": one or two sentences (max 240 chars) with the key takeaway for an executive
Rules:
- x_key and y_keys must be exact column names from the result.
- line: x is a date/time column. bar: comparing <= 15 categories. pie: share of a whole, <= 6 categories, exactly one y_key, non-negative values.
- table: no numeric column, a single row, many columns, or more than 25 categories.
- The insight may only state facts visible in the sample rows or the column statistics. Never invent numbers. If the result was truncated, say so.
- Do not repeat the question. No markdown, no commentary outside the JSON."""


def column_stats(result: ExecutionResult) -> dict[str, dict[str, Any]]:
    """Exact min/max/sum/mean over ALL returned rows for numeric columns (grounds the insight)."""
    stats: dict[str, dict[str, Any]] = {}
    for i, col in enumerate(result.columns):
        if col.type not in NUMERIC_TYPES:
            continue
        values = [float(r[i]) for r in result.rows if r[i] is not None]
        if values:
            stats[col.name] = {"min": min(values), "max": max(values), "sum": sum(values),
                               "mean": sum(values) / len(values), "nulls": len(result.rows) - len(values)}
    return stats


def _label(value: Any) -> str:
    return str(to_jsonable(value))[:40]


def _fmt(x: float) -> str:
    return f"{x:,.0f}" if abs(x) >= 100 else f"{x:,.2f}".rstrip("0").rstrip(".")


def heuristic_chart_spec(question: str, result: ExecutionResult) -> ChartSpec:
    """Deterministic fallback; always returns a valid spec."""
    title = (question.strip().rstrip("?.!") or "Query result")[:100]
    types = {c.name: c.type for c in result.columns}
    numeric = [c.name for c in result.columns if c.type in NUMERIC_TYPES and not c.name.lower().endswith("id")]
    other = [c.name for c in result.columns if c.type not in NUMERIC_TYPES]
    trunc = " Results were truncated." if result.truncated else ""
    if result.row_count == 0:
        return ChartSpec(chart_type="table", title=title, insight="No rows matched this question.", source="heuristic")
    if result.row_count == 1 or not numeric or (not other and len(numeric) < 2) or len(result.columns) > 6:
        return ChartSpec(chart_type="table", title=title,
                         insight=f"{result.row_count} row(s) returned.{trunc}", source="heuristic")
    x = other[0] if other else numeric[0]
    ys = [n for n in numeric if n != x][:3]
    if not ys:
        return ChartSpec(chart_type="table", title=title, insight=f"{result.row_count} rows returned.{trunc}",
                         source="heuristic")
    xi, yi = [c.name for c in result.columns].index(x), [c.name for c in result.columns].index(ys[0])
    rows_with_y = [r for r in result.rows if r[yi] is not None]
    top = max(rows_with_y, key=lambda r: float(r[yi])) if rows_with_y else None
    insight = (f"Highest {ys[0]}: {_fmt(float(top[yi]))} at {_label(top[xi])}. {result.row_count} rows.{trunc}"
               if top else f"{result.row_count} rows returned.{trunc}")
    if types[x] in TEMPORAL_TYPES:
        kind = "line"
    elif result.row_count <= 15:
        kind = "bar"
    else:
        return ChartSpec(chart_type="table", title=title, insight=insight, source="heuristic")
    return ChartSpec(chart_type=kind, title=title, x_key=x, y_keys=ys, insight=insight[:400], source="heuristic")


def _parse_spec(text: str) -> ChartSpec:
    cleaned = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in the reply")
    data = json.loads(cleaned[start:end + 1])
    data.pop("source", None)
    return ChartSpec.model_validate(data)


def _user_prompt(question: str, result: ExecutionResult) -> str:
    sample = result.to_records()[:SAMPLE_ROWS]
    return json.dumps({
        "question": question,
        "columns": [{"name": c.name, "type": c.type} for c in result.columns],
        "row_count": result.row_count, "truncated": result.truncated,
        "column_statistics_over_all_rows": column_stats(result),
        f"first_{min(SAMPLE_ROWS, result.row_count)}_rows": sample,
    }, default=str)


async def generate_chart_spec(llm: LLMProvider, question: str, result: ExecutionResult, *, max_tokens: int = 600,
                              ) -> tuple[ChartSpec, list[LLMCall]]:
    """Never raises: any LLM/validation failure degrades to the heuristic spec."""
    calls: list[LLMCall] = []
    cols = [(c.name, c.type) for c in result.columns]
    messages: list[dict[str, str]] = [{"role": "user", "content": _user_prompt(question, result)}]
    for purpose in ("chart_spec", "chart_repair"):
        try:
            resp = await llm.complete(CHART_SYSTEM, messages, max_tokens=max_tokens, temperature=0.0, json_mode=True)  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 - provider outage must not fail an otherwise successful query
            break
        calls.append(LLMCall(purpose=purpose, model=resp.model, latency_ms=resp.latency_ms,  # type: ignore[arg-type]
                             usage=TokenUsage(input_tokens=resp.input_tokens, output_tokens=resp.output_tokens)))
        try:
            spec = _parse_spec(resp.text)
            problems = spec.column_errors(cols)
            if not problems:
                return spec, calls
            error = "; ".join(problems)
        except (ValueError, ValidationError) as exc:
            error = str(exc).splitlines()[0][:300]
        messages += [{"role": "assistant", "content": resp.text},
                     {"role": "user", "content": f"Invalid chart spec: {error}. Return corrected JSON only."}]
    return heuristic_chart_spec(question, result), calls
