# Phase 8: prefix load gate

> **Superseded (2026-12-22).** These latency and hit-rate results do not measure the effect of
> routing and support no claim. See [why](../../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures). Kept as a record of the earlier work.

| File | Role |
| --- | --- |
| `gate_matrix.csv` | round-robin / sticky / gated, simulated |
| `gate_matrix_live.csv` | same three-way, live Colab T4 |
| `BEFORE_AFTER.md` | Sim and live tables, verdicts |

The simulation gate recovered round-robin-class TTFT. The live run confirmed the gate mechanics (it breaks hits and restores skew) but did not confirm a TTFT benefit against sticky on that run. See `BEFORE_AFTER.md` for the exact numbers.

The gate is controlled by `ATLAS_PREFIX_LOAD_MARGIN`; `0` disables it, `1` enables it.
