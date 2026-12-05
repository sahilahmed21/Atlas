# Phase 8: prefix load gate

| File | Role |
| --- | --- |
| `gate_matrix.csv` | round-robin / sticky / gated, simulated |
| `gate_matrix_live.csv` | same three-way, live Colab T4 |
| `BEFORE_AFTER.md` | Sim and live tables, verdicts |

The simulation gate recovered round-robin-class TTFT. The live run confirmed the gate mechanics (it breaks hits and restores skew) but did not confirm a TTFT benefit against sticky on that run. See `BEFORE_AFTER.md` for the exact numbers.

The gate is controlled by `ATLAS_PREFIX_LOAD_MARGIN`; `0` disables it, `1` enables it.
