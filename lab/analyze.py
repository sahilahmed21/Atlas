"""Routing analysis: the only source of a verdict. Pure and deterministic.

rows = {"bundles": [{"hash", "class", "manifest"}], "cells": [...], "requests": [...]}
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from typing import Any

from lab.spec import RoutingSpec

ANALYSIS_VERSION = "2"
METRICS = ("p50_ttft_ms", "p95_ttft_ms", "p50_latency_ms", "p95_latency_ms", "engine_hit_pct")


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _median(values: list[float]) -> float:
    return percentile(values, 0.5)


def cell_name(workload: str, rate: float, arm: str, aa: bool) -> str:
    return f"{workload}|{rate:g}|{arm}" + ("|aa" if aa else "")


def expected_cells(spec: RoutingSpec) -> list[tuple[str, float, str, bool]]:
    """Cells of one block. The A/A cell repeats one arm at the predicted condition."""
    d, c = spec.design, spec.prediction.condition
    cells = [(w.name, r, a.name, False) for w in d.workloads for r in d.rates for a in d.arms]
    return cells + [(c.workload, c.rate, d.aa, True)]


def cell_summary(cell: dict[str, Any], requests: list[dict[str, Any]]) -> dict[str, Any]:
    measured = [r for r in requests if not r["warmup"]]
    ok = [r for r in measured if r["ok"]]
    out: dict[str, Any] = {
        "requests": len(measured),
        "errors": len(measured) - len(ok),
        "error_pct": 100 * (len(measured) - len(ok)) / len(measured) if measured else None,
        "rate_deviation_pct": None,
        "engine_hit_pct": None,
    }
    if len(requests) > 1:
        sched = [r["sched_s"] for r in requests]
        sent = [r["sent_s"] for r in requests]
        span, actual = max(sched) - min(sched), max(sent) - min(sent)
        if actual > 0:
            out["rate_deviation_pct"] = 100 * abs(span / actual - 1)
    if cell.get("queries"):
        out["engine_hit_pct"] = 100 * cell["hits"] / cell["queries"]
    for field in ("ttft_ms", "latency_ms"):
        values = [r[field] for r in ok]
        for q, label in ((0.5, "p50"), (0.95, "p95")):
            out[f"{label}_{field}"] = percentile(values, q) if values else None
    return out


def cell_problems(
    spec: RoutingSpec, cell: dict[str, Any], summary: dict[str, Any]
) -> list[str]:
    v, problems = spec.validity, []
    if not cell.get("reset_verified"):
        problems.append("reset_not_verified")
    if not cell.get("queries"):
        problems.append("engine_counters_missing")
    if summary["error_pct"] is None:
        problems.append("no_requests")
    elif summary["error_pct"] > v.max_error_pct:
        problems.append(f"error_pct={summary['error_pct']:.2f}")
    if summary["requests"] != spec.design.requests_per_cell:
        problems.append(f"requests={summary['requests']}")
    deviation = summary["rate_deviation_pct"]
    if deviation is not None and deviation > v.max_rate_deviation_pct:
        problems.append(f"rate_deviation_pct={deviation:.2f}")
    return problems


def _bootstrap_median_ci(values: list[float], seed: str, samples: int) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(values)
    medians = sorted(
        _median([values[rng.randrange(n)] for _ in range(n)]) for _ in range(samples)
    )
    return medians[int(0.025 * samples)], medians[min(samples - 1, int(0.975 * samples))]


def _diffs(
    metric: str, treatment: dict[int, dict], baseline: dict[int, dict]
) -> list[float]:
    """Paired % difference per block; blocks where either side has no value are dropped."""
    out = []
    for block in sorted(treatment.keys() & baseline.keys()):
        t, b = treatment[block][metric], baseline[block][metric]
        if t is not None and b:
            out.append(100 * (t - b) / b)
    return out


def _environment(manifest: dict[str, Any]) -> str:
    """What must be identical for blocks from different bundles to be pooled."""
    replicas = {(r.get("num_gpu_blocks"), r.get("block_size")) for r in manifest["replicas"]}
    return json.dumps(
        [manifest["target"], manifest.get("git", {}).get("sha"),
         manifest.get("tokenizer_sha256"), manifest["resolved_workload"],
         sorted(replicas, key=str), sorted(manifest["gpus"])],
        sort_keys=True,
    )


def analyze(spec: RoutingSpec, rows: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    primary = {b["hash"] for b in rows["bundles"] if b["class"] == "primary"}
    used = primary or {b["hash"] for b in rows["bundles"]}
    validity: list[dict[str, Any]] = []
    if not primary:
        validity.append({"block": None, "problem": "no_primary_blocks"})
    if len({_environment(b["manifest"]) for b in rows["bundles"] if b["hash"] in used}) > 1:
        validity.append({"block": None, "problem": "environment_mismatch"})
    env_mismatch = any(v["problem"] == "environment_mismatch" for v in validity)

    requests: dict[tuple, list] = defaultdict(list)
    for r in rows["requests"]:
        if r["bundle"] in used:
            requests[(r["block"], r["cell"])].append(r)

    cells, blocks = [], defaultdict(set)
    invalid: set[int] = set()
    for cell in sorted(rows["cells"], key=lambda c: (c["block"], c["cell"])):
        if cell["bundle"] not in used:
            continue
        summary = cell_summary(cell, requests[(cell["block"], cell["cell"])])
        problems = cell_problems(spec, cell, summary)
        blocks[cell["block"]].add(cell["cell"])
        if problems:
            invalid.add(cell["block"])
            validity += [{"block": cell["block"], "cell": cell["cell"], "problem": p}
                         for p in problems]
        cells.append({**{k: cell[k] for k in ("block", "cell", "workload", "rate", "arm", "aa")},
                      **summary, "valid": not problems})
    wanted = {cell_name(*c) for c in expected_cells(spec)}
    for block, present in blocks.items():
        if wanted - present:
            invalid.add(block)
            validity.append({"block": block, "problem": f"missing_cells={sorted(wanted - present)}"})

    table: dict[tuple, dict[int, dict]] = defaultdict(dict)
    for c in cells:
        if c["block"] not in invalid:
            table[(c["workload"], c["rate"], c["arm"], c["aa"])][c["block"]] = c

    d, p = spec.design, spec.prediction
    treatment_arm, baseline_arm = p.contrast
    aa_band = {}
    cond = (p.condition.workload, p.condition.rate)
    for metric in METRICS:
        noise = _diffs(metric, table[(*cond, d.aa, True)], table[(*cond, d.aa, False)])
        aa_band[metric] = {"band_pct": max(map(abs, noise)) if noise else None, "diffs": noise}

    contrasts = []
    for workload in d.workloads:
        for rate in d.rates:
            for arm in d.arms:
                if arm.name == baseline_arm:
                    continue
                for metric in METRICS:
                    diffs = _diffs(
                        metric,
                        table[(workload.name, rate, arm.name, False)],
                        table[(workload.name, rate, baseline_arm, False)],
                    )
                    if not diffs:
                        continue
                    seed = f"{d.seed}:{workload.name}:{rate}:{arm.name}:{metric}"
                    lo, hi = _bootstrap_median_ci(diffs, seed, spec.analysis.bootstrap_samples)
                    contrasts.append({
                        "workload": workload.name, "rate": rate, "arm": arm.name,
                        "baseline": baseline_arm, "metric": metric, "diffs": diffs,
                        "median_pct": _median(diffs), "ci_pct": [lo, hi],
                        "predicted": (workload.name, rate) == cond
                        and arm.name == treatment_arm and metric == p.metric,
                    })

    verdict = "INCONCLUSIVE"
    predicted = next((c for c in contrasts if c["predicted"]), None)
    band = aa_band[p.metric]["band_pct"]
    if env_mismatch or len(invalid) > spec.validity.max_invalid_blocks:
        verdict = "INVALID"
    elif set(blocks) != set(range(d.blocks)):
        # A verdict on a partial design would be peeking.
        validity.append({"block": None, "problem": f"blocks_run={len(blocks)}/{d.blocks}"})
    elif primary and predicted and band is not None and len(predicted["diffs"]) > 1:
        # "Gain" is signed so that positive means the predicted direction.
        sign = -1 if p.direction == "lower" else 1
        median = sign * predicted["median_pct"]
        lo, hi = sorted(sign * x for x in predicted["ci_pct"])
        if lo > band or hi < -band:  # the CI excludes the A/A noise band
            if lo > band and median >= p.threshold_pct:
                verdict = "CONFIRMED"
            elif hi < p.threshold_pct:
                verdict = "REFUTED"
    return {"cells": cells, "contrasts": contrasts, "aa_band": aa_band,
            "validity": validity, "verdict": verdict}
