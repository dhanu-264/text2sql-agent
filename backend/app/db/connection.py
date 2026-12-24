"""Connection helpers. Admin = migrations/seeding. Readonly = the sandbox role."""
from __future__ import annotations

from typing import Literal

import psycopg

from app.core.config import Settings


def connect(settings: Settings, role: Literal["admin", "readonly"], *, autocommit: bool = False) -> psycopg.Connection:
    return psycopg.connect(**settings.conninfo(role), autocommit=autocommit)


def create_async_pool(settings: Settings, role: Literal["admin", "readonly"], *, max_size: int = 5):
    """Unopened psycopg async pool (autocommit). Caller does `await pool.open(wait=True)` / `await pool.close()`."""
    from psycopg_pool import AsyncConnectionPool

    return AsyncConnectionPool(
        conninfo="", kwargs={**settings.conninfo(role), "autocommit": True},
        min_size=1, max_size=max_size, open=False,
    )
