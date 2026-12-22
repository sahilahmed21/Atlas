"""Gate calibration: how often does the shipped regression gate fail when it should not, and catch
a drop when it should?

    python evals/gate_study.py [reps] [workers]

Writes results/gate-calibration/gate_calibration.csv and run_meta.json.

Method. Each cell simulates many baseline-vs-candidate eval pairs and runs them through
`gate.compare` unchanged (paired by task, task-level bootstrap, fails iff the whole 95% CI of the
pass^k delta is below 0). Trial outcomes use the exact success rule of `ScriptedModel`
(`Random(f"{seed}:{task}#{trial}:{task}").random() < q`); `test_gate_study.py` proves this
matches the full gateway + agent pipeline trial-for-trial, so no gateway is needed here.

Cells:
- coupling "independent": baseline and candidate use different seeds (a real comparison);
  "coupled": the same seed (what evals/demo.py does), so candidate passes are a subset of
  baseline passes.
- generator "uniform": one q for every task (the shipped ScriptedModel);
  "heterogeneous": per-task q_t ~ Beta(4, 1) (mean 0.8), shifted down by (q_base - q_cand) for the
  candidate. A synthetic sensitivity check, NOT the shipped model.

This is a statement about the gate's statistics on synthetic Bernoulli outcomes, not about any
real model.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))

from gate import compare  # noqa: E402
from tasks import TASKS  # noqa: E402

K = 6
Q_BASE = 0.8
Q_CANDS = (0.8, 0.75, 0.7, 0.6, 0.5)
BETA_A, BETA_B = 4.0, 1.0  # mean 0.8


def scripted_passes(seed: int, task_id: str, trial: int, q: float) -> bool:
    """ScriptedModel's success rule for user tag f"{task_id}#{trial}" (see scripted_model.py)."""
    return random.Random(f"{seed}:{task_id}#{trial}:{task_id}").random() < q


def rows(seed: int, task_qs: dict[str, float], trials: int) -> list[dict]:
    return [
        {"task_id": t, "trial": i, "passed": scripted_passes(seed, t, i, q), "status": "answered"}
        for t, q in task_qs.items() for i in range(trials)
    ]


@dataclass(frozen=True)
class Cell:
    generator: str  # uniform | heterogeneous
    coupling: str  # independent | coupled
    tasks: int
    trials: int
    q_cand: float


def task_probs(cell: Cell, rep: int) -> tuple[dict[str, float], dict[str, float]]:
    ids = [t.id for t in TASKS[: cell.tasks]]
    if cell.generator == "uniform":
        return {t: Q_BASE for t in ids}, {t: cell.q_cand for t in ids}
    rng = random.Random(f"difficulty:{rep}")  # same task difficulties for baseline and candidate
    base = {t: rng.betavariate(BETA_A, BETA_B) for t in ids}
    shift = Q_BASE - cell.q_cand
    return base, {t: min(1.0, max(0.0, q - shift)) for t, q in base.items()}


def run_cell(cell: Cell, reps: int) -> dict:
    fails, deltas, widths, true_deltas = 0, [], [], []
    for rep in range(reps):
        base_q, cand_q = task_probs(cell, rep)
        base_seed = 2 * rep
        cand_seed = base_seed if cell.coupling == "coupled" else 2 * rep + 1
        verdict = compare(rows(base_seed, base_q, cell.trials),
                          rows(cand_seed, cand_q, cell.trials), K)
        fails += not verdict.passed
        deltas.append(verdict.delta)
        widths.append(verdict.hi - verdict.lo)
        # E[unbiased pass^k estimator] = q^k per task, so the true delta is the mean of q^k gaps
        true_deltas.append(sum(cand_q[t] ** K - base_q[t] ** K for t in base_q) / len(base_q))
    lo, hi = wilson(fails, reps)
    widths.sort()
    return {
        **asdict(cell), "k": K, "q_base": Q_BASE, "reps": reps,
        "true_delta_pass_hat_k": round(sum(true_deltas) / reps, 4),
        "gate_fail_rate": round(fails / reps, 4),
        "fail_rate_ci95_lo": round(lo, 4), "fail_rate_ci95_hi": round(hi, 4),
        "mean_observed_delta": round(sum(deltas) / reps, 4),
        "median_ci_width": round(widths[len(widths) // 2], 4),
    }


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (Monte Carlo error of a fail rate)."""
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def cells() -> list[Cell]:
    out = [Cell("uniform", "independent", n, m, q)
           for n in (16, 32) for m in (6, 12) for q in Q_CANDS]
    out += [Cell("uniform", "coupled", 16, 6, q) for q in Q_CANDS]  # the demo's configuration
    out += [Cell("heterogeneous", "independent", n, m, q)
            for n, m in ((16, 6), (32, 12)) for q in Q_CANDS]
    return out


def _run(args: tuple[Cell, int]) -> dict:
    return run_cell(*args)


def main(reps: int, workers: int) -> None:
    out_dir = ROOT / "results" / "gate-calibration"
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_run, [(c, reps) for c in cells()]))
    with (out_dir / "gate_calibration.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                            text=True, cwd=ROOT).stdout.strip()
    meta = {"command": f"python evals/gate_study.py {reps} {workers}", "commit": commit,
            "reps_per_cell": reps, "cells": len(results), "k": K, "q_base": Q_BASE,
            "gate": "gate.compare (paired task bootstrap, n_boot=2000, seed=0, fail iff hi < 0)",
            "nominal_one_sided_alpha": 0.025, "python": sys.version.split()[0],
            "wall_s": round(time.perf_counter() - t0, 1)}
    (out_dir / "run_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    for r in results:
        print(f"{r['generator']:13} {r['coupling']:11} tasks={r['tasks']:2} n={r['trials']:2} "
              f"q_cand={r['q_cand']:.2f} true_d={r['true_delta_pass_hat_k']:+.3f} "
              f"fail={r['gate_fail_rate']:.3f} [{r['fail_rate_ci95_lo']:.3f},"
              f"{r['fail_rate_ci95_hi']:.3f}]")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reps", type=int, nargs="?", default=1000)
    parser.add_argument("workers", type=int, nargs="?", default=4)
    args = parser.parse_args()
    main(args.reps, args.workers)
