"""Async sandboxed execution as the readonly_agent role.

Defence in depth - even if the guardrail had a bug, each of these still holds:
  * the DB role has SELECT-only grants, default_transaction_read_only=on and statement_timeout=5s (Phase 1)
  * every query runs in an explicit READ ONLY transaction with SET LOCAL statement_timeout
  * results are streamed through a server-side cursor and capped at max_rows (+1 to detect truncation)
  * a client-side timeout (server timeout + grace) bounds even a hung connection
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import decimal
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

import psycopg
from psycopg_pool import AsyncConnectionPool

log = logging.getLogger(__name__)

ErrorKind = Literal["timeout", "syntax", "undefined_table", "undefined_column", "undefined_function",
                    "ambiguous_column", "type_mismatch", "permission", "data", "connection", "other"]

_SQLSTATE_KIND: dict[str, ErrorKind] = {
    "42601": "syntax", "42P01": "undefined_table", "42703": "undefined_column", "42883": "undefined_function",
    "42702": "ambiguous_column", "42804": "type_mismatch", "42846": "type_mismatch", "42725": "undefined_function",
    "57014": "timeout", "42501": "permission", "25006": "permission",
}


class ExecutionError(Exception):
    """A classified database failure. `message` is written for the LLM's self-correction prompt."""

    def __init__(self, kind: ErrorKind, message: str, sqlstate: str | None = None) -> None:
        super().__init__(message)
        self.kind, self.message, self.sqlstate = kind, message, sqlstate

    def __str__(self) -> str:
        return f"[{self.kind}{'/' + self.sqlstate if self.sqlstate else ''}] {self.message}"

    @classmethod
    def from_psycopg(cls, exc: psycopg.Error) -> ExecutionError:
        sqlstate = exc.sqlstate
        kind: ErrorKind = _SQLSTATE_KIND.get(sqlstate or "", "other")
        if kind == "other" and sqlstate:
            if sqlstate.startswith("22"):
                kind = "data"
            elif sqlstate.startswith(("08", "57P", "53")):
                kind = "connection"
        elif kind == "other" and isinstance(exc, psycopg.OperationalError):
            kind = "connection"
        primary = (exc.diag.message_primary or str(exc)).strip().splitlines()[0]
        if kind == "timeout":
            primary = "query exceeded the statement timeout; simplify it, add filters, or aggregate earlier"
        message = primary + (f" Hint: {exc.diag.message_hint}" if exc.diag.message_hint else "")
        if kind == "permission":
            message = "permission denied: this connection is read-only and limited to the analytics tables"
        return cls(kind, message, sqlstate)


@dataclass(frozen=True)
class ColumnMeta:
    name: str
    type: str


@dataclass
class ExecutionResult:
    columns: list[ColumnMeta]
    rows: list[tuple[Any, ...]]
    truncated: bool
    elapsed_ms: float
    row_count: int = field(init=False)

    def __post_init__(self) -> None:
        self.row_count = len(self.rows)

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]

    def to_records(self) -> list[dict[str, Any]]:
        """JSON-safe list of dicts (what the SSE API and chart node consume)."""
        names = self.column_names
        return [dict(zip(names, (to_jsonable(v) for v in row))) for row in self.rows]


def to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, decimal.Decimal):
        return None if not value.is_finite() else (int(value) if value == value.to_integral_value() else float(value))
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode()
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    return str(value)


class SandboxExecutor:
    def __init__(self, pool: AsyncConnectionPool, *, timeout_ms: int = 5000, max_rows: int = 500,
                 client_grace_ms: int = 1500) -> None:
        self._pool, self._timeout_ms, self._max_rows, self._grace_ms = pool, int(timeout_ms), max_rows, client_grace_ms

    async def execute(self, sql: str) -> ExecutionResult:
        """Run ONE already-validated SELECT. Raises ExecutionError on any failure."""
        started = time.perf_counter()
        try:
            async with asyncio.timeout((self._timeout_ms + self._grace_ms) / 1000):
                async with self._pool.connection() as conn:
                    async with conn.transaction():
                        await conn.execute("SET TRANSACTION READ ONLY")
                        await conn.execute(f"SET LOCAL statement_timeout = {self._timeout_ms}")
                        cur = conn.cursor(name=f"sbx_{uuid.uuid4().hex[:16]}")
                        await cur.execute(sql)  # type: ignore[arg-type]  # no params => '%' is literal
                        columns = [ColumnMeta(c.name, self._type_name(conn, c.type_code)) for c in cur.description or []]
                        fetched = await cur.fetchmany(self._max_rows + 1)
                        await cur.close()
        except TimeoutError:
            raise ExecutionError("timeout", "query exceeded the time limit and was cancelled") from None
        except psycopg.Error as exc:
            raise ExecutionError.from_psycopg(exc) from exc
        truncated = len(fetched) > self._max_rows
        return ExecutionResult(columns, fetched[: self._max_rows], truncated, round((time.perf_counter() - started) * 1000, 2))

    @staticmethod
    def _type_name(conn: psycopg.AsyncConnection, oid: int | None) -> str:
        info = conn.adapters.types.get(oid) if oid is not None else None
        return info.name if info else "unknown"
