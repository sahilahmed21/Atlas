# Results

`phase5/`, `phase5-live/` and `phase8/` are superseded: see [docs/CLAIMS.md](../docs/CLAIMS.md#superseded-results).

Measured artifacts only. Narrative and caveats live in [docs/RESULTS.md](../docs/RESULTS.md) and [docs/CLAIMS.md](../docs/CLAIMS.md).

| Folder | Contents | Kind |
| --- | --- | --- |
| `phase1/` | Naive Hugging Face load and OOM curve | Laptop GPU run |
| `phase2/` | Allocator, scheduler, prefix-cache toys | CPU simulation |
| `phase3/` | Naive vs vLLM load | Colab T4 run |
| `phase5/` | Routing matrix across four traffic patterns | Simulation |
| `phase5-live/` | Live two-worker routing (Phase 7) | Colab T4 run |
| `phase8/` | Load-gate matrix, simulated and live | Simulation + T4 run |
| `real/` | Recorder group-commit measurement and provider connectivity spike | Local benchmark / free-tier spike |

Every CSV records its `worker_mode`, hardware, and model where applicable. Do not mix simulated rows with live rows, or streaming TTFT with batch-wall latency.
