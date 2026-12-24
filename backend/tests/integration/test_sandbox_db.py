"""Live-database tests. Skipped automatically unless Postgres + the Phase 1 roles are reachable."""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import psycopg
import pytest
import pytest_asyncio
from pydantic import ValidationError

from app.core.config import Settings
from app.db.connection import create_async_pool
from app.sandbox.executor import ExecutionError, SandboxExecutor
from app.sandbox.runner import SandboxRunner
from tests.adversarial_corpus import ADVERSARIAL

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings() -> Settings:
    try:
        s = Settings()  # type: ignore[call-arg]
        psycopg.connect(**s.conninfo("readonly")).close()
        return s
    except (ValidationError, psycopg.OperationalError) as exc:
        pytest.skip(f"database not available: {exc}")


@pytest_asyncio.fixture
async def pool(settings: Settings) -> AsyncIterator:
    p = create_async_pool(settings, "readonly", max_size=5)
    await p.open(wait=True)
    yield p
    await p.close()


@pytest_asyncio.fixture
async def runner(pool, settings: Settings) -> SandboxRunner:
    return SandboxRunner(pool, settings)


async def test_valid_query_returns_typed_columns_and_rows(runner: SandboxRunner) -> None:
    out = await runner.run("SELECT country, COUNT(*) AS n FROM organizations GROUP BY country ORDER BY n DESC")
    assert out.ok and out.result is not None
    assert out.result.column_names == ["country", "n"]
    assert [c.type for c in out.result.columns] == ["bpchar", "int8"]
    assert out.result.row_count > 3 and out.guardrail.limit_applied


async def test_percent_signs_are_literal_not_placeholders(runner: SandboxRunner) -> None:
    out = await runner.run("SELECT COUNT(*) FROM users WHERE email LIKE '%@%.com'")
    assert out.ok and out.result is not None and out.result.rows[0][0] > 0


async def test_row_cap_is_enforced_end_to_end(runner: SandboxRunner) -> None:
    out = await runner.run("SELECT * FROM events")
    assert out.ok and out.result is not None and out.result.row_count == 500
    assert out.guardrail.limit_applied and out.executed_sql is not None and out.executed_sql.endswith("LIMIT 500")


async def test_executor_truncation_flag_when_guardrail_is_bypassed(pool) -> None:
    res = await SandboxExecutor(pool, max_rows=5).execute("SELECT * FROM events")
    assert res.row_count == 5 and res.truncated


async def test_db_errors_are_classified_with_llm_ready_text(runner: SandboxRunner) -> None:
    out = await runner.run("SELECT no_such_column FROM users")
    assert out.stage == "execution" and out.error is not None and out.error.kind == "undefined_column"
    assert "no_such_column" in (out.error_for_llm() or "")
    div = await runner.run("SELECT 1 / (COUNT(*) - COUNT(*)) FROM users")
    assert div.error is not None and div.error.kind == "data" and "zero" in div.error.message


@pytest.mark.parametrize(("label", "sql", "_code"), ADVERSARIAL[:40:3], ids=[a[0] for a in ADVERSARIAL[:40:3]])
async def test_adversarial_never_reaches_the_database(runner: SandboxRunner, label: str, sql: str, _code) -> None:
    out = await runner.run(sql)
    assert out.blocked and out.result is None and out.error is None and out.executed_sql is None


# ---- defence in depth: call the EXECUTOR directly, i.e. pretend the guardrail had a bug -------------------
@pytest.mark.parametrize("sql", [
    "UPDATE users SET is_active = false",
    "DELETE FROM events",
    "SELECT * FROM pg_shadow",
    "SELECT pg_read_file('/etc/passwd')",
    "DROP TABLE users",
])
async def test_database_layer_stops_what_the_guardrail_would_have(pool, sql: str) -> None:
    with pytest.raises(ExecutionError) as err:
        await SandboxExecutor(pool).execute(sql)
    assert err.value.kind in {"permission", "syntax"}
    async with pool.connection() as conn:  # nothing changed
        assert (await (await conn.execute("SELECT count(*) FROM users WHERE is_active")).fetchone())[0] > 0


async def test_timeout_is_enforced_and_pool_recovers(pool) -> None:
    executor = SandboxExecutor(pool, timeout_ms=700)
    started = time.perf_counter()
    with pytest.raises(ExecutionError) as err:
        await executor.execute("SELECT count(*) FROM generate_series(1, 100000000000)")
    assert err.value.kind == "timeout" and time.perf_counter() - started < 6
    assert (await executor.execute("SELECT 1 AS ok")).rows == [(1,)]


async def test_query_cannot_disable_its_own_timeout(pool) -> None:
    started = time.perf_counter()
    with pytest.raises(ExecutionError) as err:
        await SandboxExecutor(pool, timeout_ms=700).execute("SELECT set_config('statement_timeout', '0', true), pg_sleep(30)")
    assert err.value.kind == "timeout" and time.perf_counter() - started < 6


async def test_settings_do_not_leak_between_pooled_connections(pool) -> None:
    ex = SandboxExecutor(pool, timeout_ms=1234)
    await ex.execute("SELECT 1")
    async with pool.connection() as conn:
        shown = (await (await conn.execute("SELECT current_setting('statement_timeout')")).fetchone())[0]
    assert shown == "5s"  # role default restored once the transaction ended


async def test_concurrent_queries_share_a_small_pool(runner: SandboxRunner) -> None:
    outs = await asyncio.gather(*[runner.run(f"SELECT {i} AS n, COUNT(*) FROM orders") for i in range(30)])
    assert all(o.ok for o in outs) and sorted(o.result.rows[0][0] for o in outs if o.result) == list(range(30))
