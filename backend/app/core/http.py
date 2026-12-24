"""Shared JSON POST with exponential back-off on 429 / 5xx."""
from __future__ import annotations

import asyncio
from typing import Any

import httpx

RETRYABLE = (429, 500, 502, 503, 504, 529)


async def post_json(client: httpx.AsyncClient, url: str, headers: dict[str, str], payload: dict[str, Any],
                    attempts: int = 4) -> dict[str, Any]:
    delay = 1.0
    for attempt in range(1, attempts + 1):
        resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code in RETRYABLE and attempt < attempts:
            await asyncio.sleep(delay)
            delay *= 2
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError("unreachable")
