"""Ask a question end-to-end:  python -m app.agent.ask "monthly paid revenue" [--events] [--json]"""
from __future__ import annotations

import argparse
import asyncio
import json

from app.agent.runtime import AgentRuntime
from app.core.config import get_settings


async def _main(question: str, events: bool, as_json: bool) -> int:
    async with AgentRuntime(get_settings()) as rt:
        if events:
            async for ev in rt.agent.stream(question):
                brief = {k: v for k, v in ev.data.items() if k not in {"result", "tables", "examples"}}
                print(f"{ev.step:17} {ev.status:9} attempt={ev.attempt} {ev.elapsed_ms or ''}ms {json.dumps(brief, default=str)[:160]}")
            return 0
        result = await rt.agent.run(question)
    if as_json:
        print(result.model_dump_json(indent=2))
    else:
        print(f"status={result.status} retries={result.retries} tokens={result.usage.input_tokens}+{result.usage.output_tokens}")
        print(result.sql or result.message)
        if result.chart:
            print(f"[{result.chart.chart_type}] {result.chart.title}: {result.chart.insight}")
        for row in result.rows[:10]:
            print(row)
    return 0 if result.status == "success" else 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("question")
    p.add_argument("--events", action="store_true", help="stream pipeline step events")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    return asyncio.run(_main(a.question, a.events, a.json))


if __name__ == "__main__":
    raise SystemExit(main())
