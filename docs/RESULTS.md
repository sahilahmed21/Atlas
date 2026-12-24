# Results

All numbers below come from an artifact in `results/` or a reproducible command. Where a number is a simulation or a single run, the table says so.

## Recorder replay and overhead

`evals/demo.py` runs 16 SQL-agent tasks x 6 trials in record mode, then replays all 96 trials with the upstream forbidden.

| Check | Result | Artifact / command |
| --- | --- | --- |
| Recorded trials | 96 | `python evals/demo.py` |
| Byte-identical replays | 96/96 | `python evals/demo.py`, `platform/recorder/test_recorder.py` |
| Upstream calls during replay | 0 | Replay client raises if called |
| Deterministic fault injection | Same seed + step -> same fault | `fault_for` in `platform/recorder/recording.py`; `platform/recorder/test_faults.py` |

Recorder overhead, in-process ASGI with an instant fake upstream, 3 steps per run, 5 repeats per size (`results/real/group_commit.json`):

| Concurrent runs | Added p50 before group commit | Added p50 after group commit | Added p95 after group commit |
| ---: | ---: | ---: | ---: |
| 1 | 0.695 ms | 0.652 ms | -1.189 ms (noise) |
| 10 | 14.421 ms | 16.021 ms | 17.217 ms |
| 50 | 79.754 ms | 76.700 ms | 85.613 ms |

The note in the artifact is the honest reading: at 50 concurrent runs, 200 writes dropped to 4 transactions, but p50 did not improve, so the cost is per-request event-loop CPU rather than SQLite commit. Do not generalize this to a networked or real-model workload.

## Phase 1: naive Hugging Face baseline

`results/phase1/naive_load.csv`; RTX 3050 Laptop, Qwen2.5-0.5B-Instruct, 23 prompt tokens, 32 new tokens, one run per concurrency.

| Concurrent | TTFT / total (ms) | Tokens/s | Peak VRAM (MB) | Note |
| ---: | ---: | ---: | ---: | --- |
| 1 | 1670.8 | 19.15 | 969.2 | TTFT proxy = total |
| 2 | 2614.4 | 12.24 | 988.3 | |
| 4 | 4405.1 | 7.27 | 1001.8 | |
| 8 | 9242.1 | 3.46 | 1042.9 | latency cliff >5x n=1; run stopped |

This is a feasibility result, not a throughput result. The current artifacts do not contain a 32-stream, 10/10 exact-match run; do not claim one.

## Phase 3: vLLM baseline

`results/phase3/vllm_load.csv`; Colab T4, Qwen2.5-0.5B-Instruct, 23 prompt / 32 new tokens, batch-wall TTFT proxy.

| Concurrent | TTFT (ms) | Tokens/s | Status |
| ---: | ---: | ---: | --- |
| 1 | 265.9 | 120.3 | ok |
| 2 | 210.4 | 152.1 | ok |
| 4 | 215.6 | 148.4 | ok |
| 8 | 228.7 | 139.9 | ok |

## Phase 2: CPU simulations

`results/phase2/*.csv` from the toy simulators under `fundamentals/`.

| Artifact | Comparison | Result |
| --- | --- | --- |
| `scheduler.csv` | static vs continuous batching | busy fraction 0.385 -> 0.542; mean completion latency 13.5 -> 7.0 ticks |
| `allocator.csv` | contiguous vs paged allocation | paged allocation cuts reserved waste in the toy trace |
| `prefix_cache.csv` | shared vs unique prefixes | shared-prefix trace records 161 avoided prefill tokens across 7 hits |

These are CPU models. They illustrate mechanisms; they are not GPU measurements.

## Phase 5: routing simulation (superseded)

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

`results/phase5/routing_matrix.csv`; `worker_mode=simulated`, soft saturation, n=24 per cell.

| Pattern | Strategy | TTFT p50 (ms) | TTFT p95 (ms) | Cache hit % | Skew |
| --- | --- | ---: | ---: | ---: | ---: |
| high_reuse | round_robin | 147.5 | 281.25 | 0 | 0.5 |
| high_reuse | least_load | 297.5 | 556.25 | 0 | 1.0 |
| high_reuse | prefix_aware | 297.5 | 556.25 | 95.83 | 1.0 |
| low_reuse | round_robin | 237.5 | 371.25 | 0 | 0.5 |
| low_reuse | least_load | 387.5 | 646.25 | 0 | 1.0 |
| low_reuse | prefix_aware | 387.5 | 646.25 | 0 | 1.0 |
| bursty | round_robin | 167.5 | 281.25 | 0 | 0.5 |
| bursty | prefix_aware | 297.5 | 556.25 | 91.67 | 1.0 |
| steady | round_robin | 147.5 | 281.25 | 0 | 0.5 |
| steady | prefix_aware | 297.5 | 556.25 | 91.67 | 1.0 |

The simulator adds latency for every request a worker has already served, so placing all requests on one worker is slower by construction. "Cache hit %" is the router's own header, not an engine measurement.

## Phase 7: live two-worker routing (superseded)

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

`results/phase5-live/routing_matrix_live.csv`; Colab T4, vLLM 0.26.0, time-sliced dual replicas, n=24.

| Strategy | TTFT p50 (ms) | TTFT p95 (ms) | Cache hit % | Skew |
| --- | ---: | ---: | ---: | ---: |
| round_robin | 28.557 | 36.400 | 0 | 0.5 |
| prefix_aware | 33.320 | 44.787 | 95.83 | 1.0 |

The prompts shared a single 16-token KV block, so routing could save almost nothing. The difference between strategies cannot be attributed to routing.

## Phase 8: load gate (superseded)

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

`results/phase8/gate_matrix.csv` (simulation) and `results/phase8/gate_matrix_live.csv` (T4, n=24).

Live three-way:

| Strategy | Load margin | TTFT p50 (ms) | TTFT p95 (ms) | Hit % | Hit broken % | Skew |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| round_robin | 0 | 35.857 | 44.626 | 0 | 0 | 0.5 |
| prefix_aware (sticky) | 0 | 26.441 | 32.300 | 95.83 | 0 | 1.0 |
| prefix_aware + gate | 1 | 33.174 | 49.017 | 45.83 | 50.0 | 0.5 |

The rows show the gate changing placement. They say nothing about TTFT.

## Provider connectivity spike

`results/real/spike.json`; free-tier Gemini, 3 SQL tasks, 2 trials each.

| Metric | Value |
| --- | ---: |
| Trials | 6 |
| Answered / passed | 3 |
| `provider_error` | 3 |
| Requests | 39 |
| Errors | 27 |

The failures are `429` rate limits, not agent logic. The artifact's `repeat_runs_differ: true` is meaningless: it compared request hashes, which differ per trial by construction (fixed in `evals/spike.py`; the spike was not rerun). This is connectivity and retry evidence, not an eval result, and it is why the repository does not claim real-model `pass^k`.

## Real-model pilot

[`results/real-pilot/`](../results/real-pilot/README.md): 288 trials, two Gemini flash-lite models,
`temperature=0.7`. 288/288 passed, so the tasks cannot separate the models. Exploratory, no verdict.
The 800 recorded steps replay byte-identically with 0 model calls
(`python evals/replay_bundle.py results/real-pilot/bundle/recorder.db`).

## tau-bench pilot (incomplete)

[`results/tau-bench-pilot/`](../results/tau-bench-pilot/README.md): stopped by free-tier quota. No
pass rate is claimed.

## Demo

`docs/demo/atlas-demo.mp4` shows the live dashboard request path, worker and cache signals, route reason, sticky affinity, and the load-gate break. It is a product demo, not a benchmark.

## What these results do not show

- No conclusive real-model `pass^k` (the pilot saturated), no LLM judge, no human failure taxonomy.
- No multi-node, RDMA, DistServe, or Kubernetes deployment.
- No valid evidence about prefix-aware routing latency in either direction.
- No Atlas Lab experiment has been run on real hardware or a real model.
- No claim that one run generalizes across models, GPUs, or traffic patterns.

See [CLAIMS.md](CLAIMS.md) for allowed wording and [LIMITS.md](LIMITS.md) for unimplemented scope.
