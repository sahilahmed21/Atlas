# Phase 5 surprise: where naive prefix affinity loses

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

**Mode:** `worker_mode=simulated` (offline ASGI + `SimulatedWorkerClient`).
**Not GPU truth.** Soft saturation is `served_count` on the chosen worker plus in-flight loads.
**Source:** `routing_matrix.csv`, n=24 per cell.

## Headline

| Pattern | Metric | round_robin | prefix_aware | Delta |
| --- | --- | ---: | ---: | --- |
| high_reuse | TTFT p50 (ms) | 147.5 | 297.5 | prefix-aware 2.0x worse |
| high_reuse | TTFT p95 (ms) | 281.25 | 556.25 | prefix-aware 2.0x worse |
| high_reuse | router cache hit % | 0 | 95.83 | affinity works |
| high_reuse | worker skew | 0.5 | 1.0 | all traffic on one replica |

Under high prefix reuse, naive prefix-aware routing wins cache hits and loses latency.

## Why

1. A shared prefix claims one owner on the first miss, then pins every later hit to that worker.
2. The simulated worker's soft saturation grows with `served_count`.
3. Hit savings are smaller than the saturation penalty when skew reaches 1.0.
4. Round-robin spreads `served_count`, so its p50/p95 stay lower even with zero router cache hits.

This is the failure mode production routers guard with a TTFT load gate (for example, llm-d's `maxTTFTPenaltyMs`): break stickiness when the warm replica's predicted TTFT exceeds a cooler replica by too much.

The same table shows the effect is pattern-dependent: low_reuse, bursty, and steady also favor round-robin in the simulation, and prefix-aware only earns hits on the high-reuse traces.

## Not concluded

- No Colab/T4 TTFT or vLLM APC hit rates.
- Router `cache_signal` is not engine automatic prefix caching.
- No claim that round-robin always wins on GPU.

The live follow-up is in [`../phase5-live/`](../phase5-live/), and the gate is in [`../phase8/`](../phase8/).
