"""Bulk-load a Dataset into PostgreSQL with COPY, inside the caller's transaction."""
from __future__ import annotations

import logging

import psycopg
from psycopg import sql

from app.db.generators import INSERT_ORDER, Dataset

log = logging.getLogger(__name__)


def load_dataset(conn: psycopg.Connection, dataset: Dataset) -> dict[str, int]:
    """Truncate all 12 tables, COPY the dataset in FK order, resync identity sequences, ANALYZE."""
    counts: dict[str, int] = {}
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(
                sql.SQL(", ").join(sql.Identifier(name) for name in INSERT_ORDER)
            )
        )
        for table in dataset.tables:
            columns = sql.SQL(", ").join(sql.Identifier(c) for c in table.columns)
            copy_stmt = sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier(table.name), columns)
            with cur.copy(copy_stmt) as copy:
                for row in table.rows:
                    copy.write_row(row)
            cur.execute(
                sql.SQL(
                    "SELECT setval(pg_get_serial_sequence(%s, 'id'), "
                    "(SELECT COALESCE(MAX(id), 1) FROM {t}), (SELECT COUNT(*) > 0 FROM {t}))"
                ).format(t=sql.Identifier(table.name)),
                (table.name,),
            )
            counts[table.name] = len(table.rows)
            log.info("table loaded", extra={"ctx": {"table": table.name, "rows": len(table.rows)}})
        cur.execute("ANALYZE")
    return counts
