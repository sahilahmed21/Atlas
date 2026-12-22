# Phase 7: live two-worker routing

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

Live GPU-backed routing, `worker_mode=live`, n=24 per cell.

| File | Role |
| --- | --- |
| `routing_matrix_live.csv` | Colab T4 rows for round_robin and prefix_aware |
| `SURPRISE_GPU.md` | Live vs simulation verdict |

## Run metadata

| Field | Value |
| --- | --- |
| Hardware | Colab Tesla T4 |
| vLLM | 0.26.0 |
| Model | `Qwen/Qwen2.5-0.5B-Instruct` |
| Replica mode | `time_sliced_dual` (`gpu_memory_utilization ~0.4` each, ports 8001/8002) |
| Pattern | `high_reuse` |
| Strategies | `round_robin`, `prefix_aware` |
| n | 24 per strategy |

## Headline

| Strategy | TTFT p50 (ms) | TTFT p95 (ms) | Cache hit % | Skew |
| --- | ---: | ---: | ---: | ---: |
| round_robin | 28.557 | 36.400 | 0 | 0.5 |
| prefix_aware | 33.320 | 44.787 | 95.83 | 1.0 |

The router's affinity behavior matched the simulation. The large simulated latency penalty did not reproduce; a smaller sticky penalty did (~17% at p50).

## Reproduce

```powershell
uv run python benchmarks/run_routing_matrix.py --help
uv run python benchmarks/run_routing_matrix.py --worker-mode live `
  --patterns high_reuse --strategies round_robin,prefix_aware --n 24 `
  --hardware colab-t4 --vllm-version 0.26.0 `
  --replica-mode time_sliced_dual `
  --worker-a-url http://127.0.0.1:8001/v1 `
  --worker-b-url http://127.0.0.1:8002/v1
```

Every live CSV row carries `worker_mode=live`. The simulation remains under [`../phase5/`](../phase5/).
