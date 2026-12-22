# Phase 7: live GPU vs Phase 5 simulation

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

**Date:** 2026-08-12
**Mode:** `worker_mode=live`
**Hardware:** Colab Tesla T4
**vLLM:** 0.26.0
**Model:** `Qwen/Qwen2.5-0.5B-Instruct`
**Replica mode:** `time_sliced_dual` (`gpu_memory_utilization ~0.4` each, ports 8001/8002)
**Source:** `routing_matrix_live.csv`, n=24 per cell
**Metric:** streaming TTFT from Atlas to the OpenAI-compatible workers, not Phase 3 batch wall time

## Headline

| Pattern | Metric | round_robin | prefix_aware | Delta |
| --- | --- | ---: | ---: | --- |
| high_reuse | TTFT p50 (ms) | 28.557 | 33.320 | prefix-aware ~17% slower |
| high_reuse | TTFT p95 (ms) | 36.400 | 44.787 | prefix-aware ~23% slower |
| high_reuse | router cache hit % | 0 | 95.83 | affinity works |
| high_reuse | worker skew | 0.5 | 1.0 | all traffic on one replica |

**Verdict: WEAKENED.** Not confirmed, not refuted.

Routing behavior matches the simulation: 95.83% router cache hits and skew 1.0. The large simulated TTFT penalty (~2x) did not appear on live dual vLLM; a smaller sticky penalty (~1.17x-1.23x) did.

## Live vs simulation

| Metric | Sim round_robin | Sim prefix_aware | Live round_robin | Live prefix_aware |
| --- | ---: | ---: | ---: | ---: |
| TTFT p50 (ms) | 147.5 | 297.5 | 28.557 | 33.320 |
| TTFT p95 (ms) | 281.25 | 556.25 | 36.400 | 44.787 |
| Cache hit % | 0 | 95.83 | 0 | 95.83 |
| Skew | 0.5 | 1.0 | 0.5 | 1.0 |

Sim p50 ratio ~2.02x; live p50 ratio ~1.17x. Absolute milliseconds are not comparable between a soft-saturation simulation and real T4 streaming.

## Hypothesis

1. Sticky affinity still concentrates load (skew 1.0) and still produces high `cache_signal` hits.
2. The simulated worker's soft saturation overstated how badly one warm replica hurts TTFT for this small model on a time-sliced T4.
3. Real engines absorb sequential sticky traffic better than the toy latency model. The direction of the effect survives; the magnitude does not.
4. The Phase 8 load gate is still motivated by the small live penalty and the production-shaped failure mode, but not by a dramatic 2x GPU cliff.

## Not concluded

- Router `cache_signal` is not vLLM automatic prefix caching.
- No DistServe, multi-node, or RDMA claim.
- No claim that round-robin always wins on every GPU or model.
- Do not mix these streaming TTFT numbers with Phase 3 batch-wall latency.

The follow-up gate is in [`../phase8/`](../phase8/).
