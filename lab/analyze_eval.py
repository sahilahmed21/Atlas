"""Eval analysis: the only source of an eval verdict. Pure and deterministic.

rows = {"bundles": [{"hash", "class", "manifest"}], "trials": [eval_trials rows with "bundle"]}
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from gate import compare
from report import UNSCORED, per_task_counts
from stats import cluster_bootstrap_ci, paired_delta_ci, pass_at_k, pass_hat_k

from lab.spec import EvalSpec

ANALYSIS_VERSION = "2"
GRADERS = ("strict", "normalized")


def _graded(trials: list[dict[str, Any]], grader: str) -> list[dict[str, Any]]:
    return [{"task_id": t["task"], "status": t["status"], "passed": bool(t[f"passed_{grader}"]),
             "tags": t["tags"]} for t in trials]


def _metric(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    return {"mean": sum(values) / len(values), "ci95": list(cluster_bootstrap_ci(values))}


def _arm(spec: EvalSpec, name: str, trials: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "arm": name, "trials": len(trials),
        "scored": sum(t["status"] not in UNSCORED for t in trials),
        "unscored": dict(Counter(t["status"] for t in trials if t["status"] in UNSCORED)),
    }
    for grader in GRADERS:
        counts = per_task_counts(_graded(trials, grader))
        full = [counts[t] for t in sorted(counts) if counts[t][0] >= spec.k]
        out[grader] = {
            "tasks": len(full),
            "pass_at_1": _metric([pass_at_k(n, c, 1) for n, c in full]),
            "pass_hat_k": _metric([pass_hat_k(n, c, spec.k) for n, c in full]),
        }
    primary = f"passed_{spec.grader_primary}"
    out["failure_tags"] = dict(Counter(
        tag for t in trials if t["status"] not in UNSCORED and not t[primary] for tag in t["tags"]))
    return out


def _environment(manifest: dict[str, Any]) -> str:
    workload = manifest["resolved_workload"]
    return json.dumps([manifest["target"], manifest.get("git", {}).get("sha"),
                       workload.get("dataset_seed"),
                       workload.get("served_models")], sort_keys=True)


def analyze(spec: EvalSpec, rows: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    primary = {b["hash"] for b in rows["bundles"] if b["class"] == "primary"}
    used = primary or {b["hash"] for b in rows["bundles"]}
    trials = sorted((t for t in rows["trials"] if t["bundle"] in used),
                    key=lambda t: (t["arm"], t["task"], t["trial"]))
    by_arm = {a.name: [t for t in trials if t["arm"] == a.name] for a in spec.arms}
    validity: list[dict[str, Any]] = []
    if not primary:
        validity.append({"block": None, "problem": "no_primary_trials"})
    mismatch = len({_environment(b["manifest"]) for b in rows["bundles"]
                    if b["hash"] in used}) > 1
    if mismatch:
        validity.append({"block": None, "problem": "environment_mismatch"})
    designed = len(spec.arms) * len(spec.tasks) * spec.k
    if len(trials) != designed:
        validity.append({"block": None, "problem": f"trials_run={len(trials)}/{designed}"})

    treatment, baseline = spec.prediction.contrast
    k = spec.k if spec.prediction.metric == "pass_hat_k" else 1
    estimate = pass_hat_k if spec.prediction.metric == "pass_hat_k" else pass_at_k
    gates, contrast, skipped_tasks = [], None, len(spec.tasks)
    for arm in by_arm:
        if arm == baseline or not by_arm[arm] or not by_arm[baseline]:
            continue
        for grader in GRADERS:
            base, cand = _graded(by_arm[baseline], grader), _graded(by_arm[arm], grader)
            try:
                gate = compare(base, cand, spec.k)
            except ValueError as exc:
                validity.append({"block": None, "problem": f"gate {arm}/{grader}: {exc}"})
                continue
            gates.append({"candidate": arm, "baseline": baseline, "grader": grader,
                          "delta": gate.delta, "lo": gate.lo, "hi": gate.hi,
                          "passed": gate.passed, "skipped": list(gate.skipped)})
            if arm == treatment and grader == spec.grader_primary:
                base_n, cand_n = per_task_counts(base), per_task_counts(cand)
                tasks = [t for t in spec.tasks
                         if t not in gate.skipped and t in base_n and t in cand_n]
                skipped_tasks = len(spec.tasks) - len(tasks)
                delta, lo, hi = paired_delta_ci([estimate(*base_n[t], k) for t in tasks],
                                                [estimate(*cand_n[t], k) for t in tasks])
                contrast = {"arm": arm, "baseline": baseline, "metric": spec.prediction.metric,
                            "grader": grader, "tasks": len(tasks), "delta_points": 100 * delta,
                            "ci_points": [100 * lo, 100 * hi]}
    if skipped_tasks:
        validity.append({"block": None, "problem": f"skipped_tasks={skipped_tasks}"})

    verdict = "INCONCLUSIVE"
    if mismatch or skipped_tasks > spec.max_skipped_tasks:
        verdict = "INVALID"
    elif primary and len(trials) == designed and contrast and contrast["tasks"] > 1:
        # Signed so that positive means the predicted direction.
        sign = -1 if spec.prediction.direction == "lower" else 1
        gain = sign * contrast["delta_points"]
        lo, hi = sorted(sign * x for x in contrast["ci_points"])
        if lo > 0 and gain >= spec.prediction.threshold_points:
            verdict = "CONFIRMED"
        elif (lo > 0 or hi < 0) and hi < spec.prediction.threshold_points:
            verdict = "REFUTED"

    return {
        "grader_primary": spec.grader_primary, "grader_version": spec.grader_version, "k": spec.k,
        "arms": [_arm(spec, name, found) for name, found in by_arm.items()],
        "gates": gates, "contrast": contrast,
        "trials": [{key: t[key] for key in
                    ("bundle", "arm", "task", "trial", "attempt", "seed", "run_id", "status",
                     "scored", "passed_strict", "passed_normalized", "tags", "final_text")}
                   for t in trials],
        "validity": validity, "verdict": verdict,
    }
