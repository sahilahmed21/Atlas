"""Open-loop load: seeded Poisson arrivals, sent on schedule whether or not earlier ones finished."""

from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class Planned:
    at_s: float
    prefix: int
    warmup: bool


def plan(
    seed: str, rps: float, measured: int, warmup_s: float, prefixes: int, hot_share: float | None
) -> list[Planned]:
    """Arrivals for warmup_s plus exactly `measured` requests; the same seed gives the same list."""
    rng = random.Random(seed)
    out: list[Planned] = []
    at, counted = 0.0, 0
    while counted < measured:
        at += rng.expovariate(rps)
        if hot_share is None or prefixes == 1:
            prefix = rng.randrange(prefixes)
        elif rng.random() < hot_share:
            prefix = 0
        else:
            prefix = rng.randrange(1, prefixes)
        warmup = at < warmup_s
        counted += not warmup
        out.append(Planned(at, prefix, warmup))
    return out


async def _one(client: httpx.AsyncClient, body: dict[str, Any], row: dict[str, Any]) -> None:
    start = time.perf_counter()
    try:
        async with client.stream("POST", "/v1/chat/completions", json=body) as res:
            row["status"] = res.status_code
            row["worker_id"] = res.headers.get("x-atlas-worker-id")
            row["cache_signal"] = res.headers.get("x-atlas-cache-signal")
            res.raise_for_status()
            done = False
            async for line in res.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    done = True
                    continue
                chunk = json.loads(data)
                usage = chunk.get("usage")
                if usage:
                    row["completion_tokens"] = usage.get("completion_tokens")
                    details = usage.get("prompt_tokens_details") or {}
                    row["cached_tokens"] = details.get("cached_tokens")
                delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
                if row["ttft_ms"] is None and delta.get("content"):
                    row["ttft_ms"] = (time.perf_counter() - start) * 1000
        row["latency_ms"] = (time.perf_counter() - start) * 1000
        row["ok"] = done and row["ttft_ms"] is not None
        if not row["ok"]:
            row["error"] = "truncated or empty stream"
    except (httpx.HTTPError, ValueError) as exc:
        row["error"] = type(exc).__name__


async def run_load(
    base_url: str, api_key: str, planned: list[Planned], bodies: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=100),
        timeout=120.0,
        trust_env=False,
    ) as client:
        rows: list[dict[str, Any]] = []
        tasks = []
        start = time.perf_counter()
        for index, (item, body) in enumerate(zip(planned, bodies, strict=True)):
            await asyncio.sleep(max(0.0, item.at_s - (time.perf_counter() - start)))
            row = {"idx": index, "warmup": item.warmup, "prefix": item.prefix,
                   "sched_s": item.at_s, "sent_s": time.perf_counter() - start,
                   "ok": False, "status": None, "ttft_ms": None, "latency_ms": None,
                   "worker_id": None, "cache_signal": None, "completion_tokens": None,
                   "cached_tokens": None, "error": None}
            rows.append(row)
            tasks.append(asyncio.create_task(_one(client, body, row)))
        await asyncio.gather(*tasks)
        return rows
