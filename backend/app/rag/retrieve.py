"""Try the retriever:  python -m app.rag.retrieve "monthly revenue by plan" [--json] [--context]"""
from __future__ import annotations

import argparse
import asyncio

from app.core.config import get_settings
from app.db.connection import create_async_pool
from app.rag.embeddings import get_embedder
from app.rag.retriever import RetrievalResult, SchemaRetriever


async def retrieve_once(question: str) -> RetrievalResult:
    settings = get_settings()
    pool = create_async_pool(settings, "admin", max_size=2)
    await pool.open(wait=True)
    try:
        return await SchemaRetriever(pool, get_embedder(settings), settings).retrieve(question)
    finally:
        await pool.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--context", action="store_true", help="print the rendered prompt context")
    args = parser.parse_args()
    result = asyncio.run(retrieve_once(args.question))
    if args.json:
        print(result.model_dump_json(indent=2))
    elif args.context:
        print(result.to_prompt_context())
    else:
        print(f"model={result.embedding_model}  timings_ms={result.timings_ms}")
        for t in result.tables:
            score = "  fk " if t.score is None else f"{t.score:.3f}"
            print(f"  table  {score}  {t.name}  ({t.reason})")
        for e in result.examples:
            print(f"  shot   {e.score:.3f}  [{e.difficulty}] {e.question}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
