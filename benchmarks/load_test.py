#!/usr/bin/env python3
"""Small concurrent load smoke test for a running gateway.

This is not a capacity benchmark: it measures one machine, localhost, and no real model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter

import httpx

MODEL_DEFAULT = "Qwen/Qwen2.5-0.5B-Instruct"


def _body(model: str) -> dict:
    return {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with one short sentence."}],
    }


async def _one(client: httpx.AsyncClient, body: dict, headers: dict) -> tuple[int, float, str]:
    started = time.perf_counter()
    try:
        res = await client.post("/v1/chat/completions", json=body, headers=headers)
        elapsed = (time.perf_counter() - started) * 1000
        return res.status_code, elapsed, "" if res.status_code < 400 else res.text[:160]
    except httpx.HTTPError as exc:
        return 0, (time.perf_counter() - started) * 1000, str(exc)[:160]


async def run(
    base_url: str,
    key: str,
    model: str,
    requests_count: int,
    concurrency: int,
    timeout_s: float,
) -> dict:
    headers = {"Authorization": f"Bearer {key}"}
    body = _body(model)
    sem = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    statuses: Counter[int] = Counter()
    errors: list[str] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=timeout_s) as client:

        async def one() -> None:
            async with sem:
                status, ms, error = await _one(client, body, headers)
                statuses[status] += 1
                latencies.append(ms)
                if error:
                    errors.append(error)

        started = time.perf_counter()
        await asyncio.gather(*(one() for _ in range(requests_count)))
        wall_s = time.perf_counter() - started

    ordered = sorted(latencies)

    def percentile(p: float) -> float:
        if not ordered:
            return 0.0
        idx = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * p)))
        return ordered[idx]

    return {
        "requests": requests_count,
        "concurrency": concurrency,
        "wall_s": round(wall_s, 3),
        "throughput_rps": round(requests_count / wall_s, 2) if wall_s else None,
        "statuses": dict(sorted(statuses.items())),
        "latency_ms": {
            "mean": round(statistics.fmean(ordered), 2) if ordered else None,
            "p50": round(percentile(0.50), 2),
            "p95": round(percentile(0.95), 2),
            "max": round(ordered[-1], 2) if ordered else None,
        },
        "error_samples": errors[:5],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Atlas gateway load smoke test")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--key", default="sk-atlas-demo-key")
    parser.add_argument("--model", default=MODEL_DEFAULT)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args()
    if args.requests < 1 or args.concurrency < 1:
        parser.error("--requests and --concurrency must be positive")

    result = asyncio.run(
        run(
            args.base_url,
            args.key,
            args.model,
            args.requests,
            args.concurrency,
            args.timeout,
        )
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
