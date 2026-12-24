"""Read table/column/constraint metadata from the live catalog and render compact schema text."""
from __future__ import annotations

import re
from dataclasses import dataclass

import psycopg

_TYPE_ALIASES = {
    "timestamp with time zone": "timestamptz", "timestamp without time zone": "timestamp",
    "character varying": "varchar", "double precision": "float8", "character(2)": "char(2)", "character(3)": "char(3)",
}
_LITERAL = re.compile(r"'([^']*)'::")


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    type: str
    not_null: bool
    comment: str | None
    is_pk: bool = False
    fk: str | None = None  # "parent_table.column"
    allowed: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableInfo:
    name: str
    comment: str | None
    columns: tuple[ColumnInfo, ...]

    @property
    def referenced_tables(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for c in self.columns:
            if c.fk:
                seen.setdefault(c.fk.split(".")[0], None)
        return tuple(seen)

    def render(self) -> str:
        head = f"TABLE {self.name}" + (f" -- {self.comment}" if self.comment else "")
        lines = [head]
        for c in self.columns:
            parts = [f"  {c.name} {_TYPE_ALIASES.get(c.type, c.type)}"]
            if c.is_pk:
                parts.append("PK")
            elif c.not_null:
                parts.append("NOT NULL")
            if c.fk:
                parts.append(f"-> {c.fk}")
            if c.allowed:
                parts.append("[" + "|".join(c.allowed) + "]")
            if c.comment:
                parts.append(f"-- {c.comment}")
            lines.append(" ".join(parts))
        return "\n".join(lines)


_COLUMNS_SQL = """
SELECT c.relname::text, obj_description(c.oid, 'pg_class')::text, a.attname::text,
       format_type(a.atttypid, a.atttypmod)::text, a.attnotnull, col_description(c.oid, a.attnum)::text
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE n.nspname = 'public' AND c.relkind = 'r'
ORDER BY c.relname, a.attnum
"""

_CONSTRAINTS_SQL = """
SELECT con.contype::text, c.relname::text, a.attname::text, fc.relname::text, fa.attname::text,
       pg_get_constraintdef(con.oid)::text
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = con.conkey[1]
LEFT JOIN pg_class fc ON fc.oid = con.confrelid
LEFT JOIN pg_attribute fa ON fa.attrelid = con.confrelid AND fa.attnum = con.confkey[1]
WHERE n.nspname = 'public' AND con.contype IN ('p', 'f', 'c') AND array_length(con.conkey, 1) = 1
"""


def introspect(conn: psycopg.Connection) -> list[TableInfo]:
    """All base tables in schema `public`, ordered by name."""
    pk: set[tuple[str, str]] = set()
    fk: dict[tuple[str, str], str] = {}
    allowed: dict[tuple[str, str], tuple[str, ...]] = {}
    for contype, table, column, ftable, fcolumn, definition in conn.execute(_CONSTRAINTS_SQL):
        key = (table, column)
        if contype == "p":
            pk.add(key)
        elif contype == "f":
            fk[key] = f"{ftable}.{fcolumn}"
        else:
            values = tuple(dict.fromkeys(_LITERAL.findall(definition)))
            if len(values) >= 2:
                allowed[key] = values

    grouped: dict[str, tuple[str | None, list[ColumnInfo]]] = {}
    for table, tcomment, column, ctype, not_null, ccomment in conn.execute(_COLUMNS_SQL):
        key = (table, column)
        info = ColumnInfo(column, ctype, bool(not_null), ccomment, key in pk, fk.get(key), allowed.get(key, ()))
        grouped.setdefault(table, (tcomment, []))[1].append(info)
    return [TableInfo(name, comment, tuple(cols)) for name, (comment, cols) in sorted(grouped.items())]
