"""Regression gate: fail when the candidate's pass^k is credibly lower than the baseline's."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from report import per_task_counts
from stats import paired_delta_ci, pass_hat_k


@dataclass(frozen=True)
class GateResult:
    passed: bool
    delta: float  # mean per-task pass^k, candidate minus baseline
    lo: float
    hi: float
    skipped: tuple[str, ...] = ()  # tasks with fewer than k scored trials on either side


def compare(
    base_rows: Sequence[dict[str, Any]], cand_rows: Sequence[dict[str, Any]], k: int, seed: int = 0
) -> GateResult:
    """Paired by task. Fails only if the whole 95% CI of the delta is below zero (a real drop
    beyond noise), so a noisy re-run of the same model does not trip the gate."""
    ids = {r["task_id"] for r in base_rows}
    if ids != {r["task_id"] for r in cand_rows}:
        raise ValueError("baseline and candidate must cover the same tasks")
    base_n, cand_n = per_task_counts(base_rows), per_task_counts(cand_rows)
    tasks = sorted(t for t in ids
                   if base_n.get(t, (0, 0))[0] >= k and cand_n.get(t, (0, 0))[0] >= k)
    if not tasks:
        raise ValueError(f"no task has at least k={k} scored trials on both sides")
    delta, lo, hi = paired_delta_ci(
        [pass_hat_k(*base_n[t], k) for t in tasks], [pass_hat_k(*cand_n[t], k) for t in tasks],
        seed=seed)
    return GateResult(passed=not hi < 0, delta=delta, lo=lo, hi=hi,
                      skipped=tuple(sorted(ids - set(tasks))))


async def first_divergence(
    recorder_a: Any, recorder_b: Any, tenant_id: str, run_a: str, run_b: str
) -> int | None:
    """Index of the first step whose request differs between two recorded runs (None = identical).

    Step i's request includes everything the model saw before it, so the first differing hash is
    the step where the two runs' histories parted ways.
    """
    a = await recorder_a.get_run(tenant_id, run_a)
    b = await recorder_b.get_run(tenant_id, run_b)
    if a is None or b is None:
        raise ValueError("unknown run")
    ha = [s["req_hash"] for s in a["steps"]]
    hb = [s["req_hash"] for s in b["steps"]]
    for i, (x, y) in enumerate(zip(ha, hb)):
        if x != y:
            return i
    return None if len(ha) == len(hb) else min(len(ha), len(hb))
