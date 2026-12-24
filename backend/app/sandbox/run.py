"""Try it:  python -m app.sandbox.run "SELECT country, count(*) FROM organizations GROUP BY 1" """
from __future__ import annotations

import argparse
import asyncio
import json

from app.core.config import get_settings
from app.db.connection import create_async_pool
from app.sandbox.runner import SandboxRunner


async def _main(sql: str, as_json: bool) -> int:
    settings = get_settings()
    pool = create_async_pool(settings, "readonly", max_size=2)
    await pool.open(wait=True)
    try:
        out = await SandboxRunner(pool, settings).run(sql)
    finally:
        await pool.close()
    if as_json:
        print(json.dumps({"stage": out.stage, "sql": out.executed_sql, "error": out.error_for_llm(),
                          "rows": out.result.to_records() if out.result else None}, indent=2))
        return 0 if out.ok else 1
    print(f"stage={out.stage}  elapsed={out.elapsed_ms}ms  sql={out.executed_sql}")
    if out.error_for_llm():
        print("error:", out.error_for_llm())
    if out.result:
        print(" | ".join(out.result.column_names))
        for row in out.result.rows[:20]:
            print(" | ".join(str(v) for v in row))
        print(f"({out.result.row_count} rows{', truncated' if out.result.truncated else ''})")
    return 0 if out.ok else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sql")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    return asyncio.run(_main(args.sql, args.json))


if __name__ == "__main__":
    raise SystemExit(main())
