"""AST-level SQL guardrail (sqlglot, PostgreSQL dialect).

Policy - a statement is executable only if ALL of these hold:
  1. it parses, and is exactly ONE statement
  2. the root is SELECT / WITH...SELECT / set-operation of SELECTs (no DDL, DML, COPY, SET, EXPLAIN, DO, ...)
  3. no node anywhere in the tree is a write or side effect (data-modifying CTE, SELECT INTO, FOR UPDATE, ...)
  4. it calls no denied function (pg_sleep, pg_read_file, dblink, set_config, query_to_xml, ...)
  5. it reads only allow-listed tables of schema public (so pg_shadow, pg_catalog.*, information_schema.*,
     agent_meta.* are unreachable even though the DB role is the real security boundary)
  6. the outermost query is capped at `max_rows` (LIMIT injected or clamped)

The SQL that is returned for execution is the guardrail's own re-generation of the validated AST
(comments stripped), never the caller's original text - this removes parser-differential tricks.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

logging.getLogger("sqlglot").setLevel(logging.ERROR)  # silence "falling back to Command" warnings

DEFAULT_ALLOWED_TABLES: frozenset[str] = frozenset({
    "users", "organizations", "subscriptions", "plans", "invoices", "payments", "products", "orders",
    "order_items", "support_tickets", "marketing_campaigns", "events",
})
MAX_ROWS = 500
MAX_SQL_CHARS = 10_000

_SET_OPERATION = getattr(exp, "SetOperation", exp.Union)


def _classes(*names: str) -> tuple[type[exp.Expression], ...]:
    return tuple(getattr(exp, n) for n in names if hasattr(exp, n))


# Any of these anywhere in the tree => rejected (covers data-modifying CTEs and statement-level fallbacks).
_FORBIDDEN_NODES = _classes(
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "TruncateTable", "Grant",
    "Copy", "Set", "Use", "Transaction", "Commit", "Rollback", "Pragma", "LoadData", "Command", "Analyze",
    "Show", "Describe", "Kill", "Comment", "Refresh", "Declare", "Execute",
)
_FUNCTION_DENY_EXACT = frozenset({
    "set_config", "current_setting", "nextval", "setval", "currval", "ts_stat", "pg_notify",
    "pg_sleep", "pg_stat_file", "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf",
    "pg_rotate_logfile", "pg_export_snapshot", "pg_promote",
})
_FUNCTION_DENY_PREFIX = (
    "pg_read_", "pg_ls_", "pg_file_", "pg_sleep", "pg_advisory", "pg_logical", "pg_replication", "pg_create_",
    "pg_drop_", "pg_switch_", "pg_get_", "pg_backup", "pg_start_", "pg_stop_", "lo_", "dblink", "query_to_xml",
    "cursor_to_xml", "table_to_xml", "schema_to_xml", "database_to_xml", "txid_",
)


class ViolationCode(StrEnum):
    EMPTY = "empty_query"
    TOO_LONG = "query_too_long"
    PARSE_ERROR = "parse_error"
    MULTIPLE_STATEMENTS = "multiple_statements"
    NOT_SELECT = "not_select"
    FORBIDDEN_STATEMENT = "forbidden_statement"
    SELECT_INTO = "select_into"
    ROW_LOCKING = "row_locking"
    FORBIDDEN_FUNCTION = "forbidden_function"
    FORBIDDEN_TABLE = "forbidden_table"
    UNSTABLE_ROUNDTRIP = "unstable_roundtrip"


@dataclass(frozen=True)
class Violation:
    code: ViolationCode
    message: str


@dataclass(frozen=True)
class GuardrailResult:
    allowed: bool
    sql: str | None                    # normalised, LIMIT-capped SQL; None when blocked
    violations: tuple[Violation, ...]
    limit_applied: bool = False        # True if a LIMIT was injected or clamped
    tables: tuple[str, ...] = ()       # physical tables referenced

    @property
    def codes(self) -> frozenset[ViolationCode]:
        return frozenset(v.code for v in self.violations)

    def error_message(self) -> str:
        """Message fed back to the SQL generator on the self-correction loop."""
        return "SQL blocked by guardrail: " + "; ".join(f"[{v.code}] {v.message}" for v in self.violations)


def pretty_sql(sql: str) -> str:
    """Multi-line, indented rendering for DISPLAY only. It re-validates to the same normalised SQL (tested)."""
    try:
        return sqlglot.parse_one(sql, read="postgres").sql(dialect="postgres", pretty=True, comments=False)
    except SqlglotError:
        return sql


def _blocked(*violations: Violation) -> GuardrailResult:
    return GuardrailResult(False, None, tuple(violations))


def _int_literal(node: exp.Expression | None) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string and node.name.isdigit():
        return int(node.name)
    return None


class SqlGuardrail:
    def __init__(self, allowed_tables: frozenset[str] = DEFAULT_ALLOWED_TABLES, max_rows: int = MAX_ROWS,
                 max_chars: int = MAX_SQL_CHARS) -> None:
        self.allowed_tables = frozenset(t.lower() for t in allowed_tables)
        self.max_rows = max_rows
        self.max_chars = max_chars

    # ------------------------------------------------------------------ public
    def validate(self, sql: str) -> GuardrailResult:
        if not sql or not sql.strip():
            return _blocked(Violation(ViolationCode.EMPTY, "the query is empty"))
        if len(sql) > self.max_chars:
            return _blocked(Violation(ViolationCode.TOO_LONG, f"query exceeds {self.max_chars} characters"))
        try:
            statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
        except SqlglotError as exc:
            detail = str(exc).strip().splitlines()[0][:200]
            return _blocked(Violation(ViolationCode.PARSE_ERROR, f"could not parse as PostgreSQL: {detail}"))
        if not statements:
            return _blocked(Violation(ViolationCode.EMPTY, "the query contains no statement"))
        if len(statements) > 1:
            return _blocked(Violation(ViolationCode.MULTIPLE_STATEMENTS,
                                      f"{len(statements)} statements found; send exactly one SELECT"))

        root = statements[0]
        while isinstance(root, exp.Subquery) and isinstance(root.this, (exp.Select, _SET_OPERATION)):
            root = root.this  # "(SELECT ...)" -> SELECT
        if not isinstance(root, (exp.Select, _SET_OPERATION)):
            return _blocked(Violation(ViolationCode.NOT_SELECT,
                                      f"only SELECT / WITH ... SELECT is allowed (got {type(root).__name__})"))

        violations = self._scan(root)
        if violations:
            return _blocked(*violations)

        root = root.copy()
        limit_applied = self._enforce_limit(root)
        normalised = root.sql(dialect="postgres", comments=False)
        try:  # the regenerated text must be a fixed point, otherwise we cannot vouch for what Postgres will see
            again = sqlglot.parse_one(normalised, read="postgres").sql(dialect="postgres", comments=False)
        except SqlglotError:
            again = None
        if again != normalised:
            return _blocked(Violation(ViolationCode.UNSTABLE_ROUNDTRIP,
                                      "query could not be normalised safely; rewrite it more simply"))
        tables = tuple(sorted({t.name.lower() for t in root.find_all(exp.Table) if isinstance(t.this, exp.Identifier)}
                              - self._cte_names(root)))
        return GuardrailResult(True, normalised, (), limit_applied, tables)

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _cte_names(root: exp.Expression) -> set[str]:
        return {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}

    def _scan(self, root: exp.Expression) -> list[Violation]:
        out: list[Violation] = []
        seen: set[tuple[ViolationCode, str]] = set()

        def add(code: ViolationCode, message: str) -> None:
            if (code, message) not in seen:
                seen.add((code, message))
                out.append(Violation(code, message))

        for node in root.find_all(exp.Expression):
            if isinstance(node, exp.Into):
                add(ViolationCode.SELECT_INTO, "SELECT ... INTO creates a table and is not allowed")
            elif isinstance(node, exp.Lock):
                add(ViolationCode.ROW_LOCKING, "FOR UPDATE / FOR SHARE row locking is not allowed")
            elif _FORBIDDEN_NODES and isinstance(node, _FORBIDDEN_NODES):
                add(ViolationCode.FORBIDDEN_STATEMENT,
                    f"{type(node).__name__.upper()} is not allowed anywhere in the query (including inside a CTE)")
            elif isinstance(node, exp.Func):
                name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
                if name in _FUNCTION_DENY_EXACT or name.startswith(_FUNCTION_DENY_PREFIX):
                    add(ViolationCode.FORBIDDEN_FUNCTION, f"function {name}() is not allowed")

        ctes = self._cte_names(root)
        for cte in sorted(ctes):
            if cte.startswith("pg_"):  # unqualified pg_* resolves to pg_catalog: a CTE must not mask that check
                add(ViolationCode.FORBIDDEN_TABLE, f"CTE name '{cte}' is reserved; choose another alias")
        allowed_list = ", ".join(sorted(self.allowed_tables))
        for table in root.find_all(exp.Table):
            if not isinstance(table.this, exp.Identifier):
                continue  # table-valued function; its name was checked against the function deny-list above
            name, schema, catalog = table.name.lower(), table.db.lower(), table.catalog.lower()
            if catalog or (schema and schema != "public"):
                qualified = ".".join(p for p in (catalog, schema, name) if p)
                add(ViolationCode.FORBIDDEN_TABLE, f"schema-qualified table '{qualified}' is not accessible; "
                                                   f"use only: {allowed_list}")
            elif not schema and name in ctes:
                continue
            elif name not in self.allowed_tables:
                add(ViolationCode.FORBIDDEN_TABLE, f"table '{name}' does not exist or is not accessible; "
                                                   f"use only: {allowed_list}")
        return out

    def _enforce_limit(self, root: exp.Expression) -> bool:
        """Ensure the OUTERMOST query returns <= max_rows. Returns True if the SQL was changed."""
        current = root.args.get("limit")
        existing: int | None = None
        if isinstance(current, exp.Limit):
            existing = _int_literal(current.expression)
        elif isinstance(current, exp.Fetch):
            existing = _int_literal(current.args.get("count"))
        if existing is not None and existing <= self.max_rows and isinstance(current, exp.Limit):
            return False
        new_value = min(existing, self.max_rows) if existing is not None else self.max_rows
        root.set("limit", exp.Limit(expression=exp.Literal.number(new_value)))
        return True
