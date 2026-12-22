# Phase 5: routing simulation

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

Offline routing matrix, `worker_mode=simulated`, n=24 per cell.

| File | Role |
| --- | --- |
| `routing_matrix.csv` | 4 traffic patterns x 3 strategies |
| `SURPRISE.md` | Where naive prefix affinity loses, and why |

Reproduce:

```powershell
uv run python benchmarks/run_routing_matrix.py
```

This is a soft-saturation simulation. It is not GPU truth. See the live follow-up in [`../phase5-live/`](../phase5-live/).
