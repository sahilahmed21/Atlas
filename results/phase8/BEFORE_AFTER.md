# Phase 8: before / after the load gate

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

**Gate:** `ATLAS_PREFIX_LOAD_MARGIN` / `load_margin`, default `0` (off); gated cell uses `1`.
**Pressure signal:** in-flight requests plus soft `served_counts` when margin > 0. This is a sequential free-path proxy, not llm-d EPP.

## Simulation three-way

Source: `gate_matrix.csv`.

| Strategy | load_margin | TTFT p50 | TTFT p95 | Hit % | Hit broken % | Skew |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| round_robin | 0 | 147.5 | 281.25 | 0 | 0 | 0.5 |
| prefix_aware (sticky) | 0 | 297.5 | 556.25 | 95.83 | 0 | 1.0 |
| prefix_aware + gate | 1 | 147.5 | 281.25 | 45.83 | 50.0 | 0.5 |

**Sim verdict:** the gate recovers sticky TTFT to round-robin class on the soft-saturation model.

## Live three-way

Source: `gate_matrix_live.csv`. Hardware: Colab T4, vLLM 0.26.0, `time_sliced_dual`, n=24, streaming TTFT.

| Strategy | load_margin | TTFT p50 | TTFT p95 | Hit % | Hit broken % | Skew |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| round_robin | 0 | 35.857 | 44.626 | 0 | 0 | 0.5 |
| prefix_aware (sticky) | 0 | 26.441 | 32.300 | 95.83 | 0 | 1.0 |
| prefix_aware + gate | 1 | 33.174 | 49.017 | 45.83 | 50.0 | 0.5 |

**Live verdict: mechanics confirmed, TTFT benefit not confirmed on this run.**

- The gate fires as designed: `hit_broken=50%`, skew 1.0 -> 0.5, matching the simulation shape.
- On this T4 dual-vLLM run, sticky was fastest; gated was ~1.25x slower than sticky at p50 and landed between sticky and round-robin.
- This differs from the Phase 7 live cell (sticky ~1.17x worse than round-robin). Run variance and warming on a time-sliced T4 are plausible; do not force one narrative.
- Absolute milliseconds are not comparable to the simulation.

## Honesty

- The gate is a heuristic, not llm-d EPP or a real engine TTFT predictor.
- Router `cache_signal` is not vLLM automatic prefix caching.
- OTel `Failed to detach context` noise under `TestClient` + streaming is a known annoyance; the CSV still wrote successfully.

## Reproduce

```powershell
uv run python benchmarks/run_routing_matrix.py --phase8 --n 24
uv run python benchmarks/run_routing_matrix.py --phase8 --worker-mode live --n 24 `
  --hardware colab-t4 --vllm-version 0.26.0 --replica-mode time_sliced_dual `
  --out results/phase8/gate_matrix_live.csv
```
