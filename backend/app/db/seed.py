"""Seed CLI:  python -m app.db.seed [--seed 42] [--scale 1.0] [--end-date 2026-11-30] [--dry-run]"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import date

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.connection import connect
from app.db.generators import build_dataset
from app.db.loader import load_dataset

log = logging.getLogger("seed")


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Deterministically seed the analytics database.")
    parser.add_argument("--seed", type=int, default=settings.seed)
    parser.add_argument("--scale", type=float, default=settings.seed_scale)
    parser.add_argument("--end-date", type=date.fromisoformat, default=settings.seed_end_date)
    parser.add_argument("--dry-run", action="store_true", help="generate in memory and print counts; no DB writes")
    args = parser.parse_args(argv)

    configure_logging(settings.log_level)
    started = time.perf_counter()
    dataset = build_dataset(seed=args.seed, end_date=args.end_date, scale=args.scale)
    log.info("dataset generated", extra={"ctx": {
        "seed": args.seed, "scale": args.scale, "end_date": args.end_date.isoformat(),
        "digest": dataset.digest(), "counts": dataset.counts(),
        "seconds": round(time.perf_counter() - started, 2),
    }})
    if args.dry_run:
        return 0

    with connect(settings, "admin") as conn:  # commits on clean exit, rolls back on error
        load_dataset(conn, dataset)
    log.info("seed complete", extra={"ctx": {"total_rows": sum(dataset.counts().values()),
                                             "seconds": round(time.perf_counter() - started, 2)}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
