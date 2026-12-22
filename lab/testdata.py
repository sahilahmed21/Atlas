"""Small specs and synthetic evidence shared by the Lab tests and the CI smoke."""

from __future__ import annotations

import json
import random
import socket
import time
import zipfile
from pathlib import Path
from typing import Any

from lab import bundle
from lab.analyze import cell_name, expected_cells
from lab.spec import parse_spec, spec_hash


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def routing_spec(**design: Any) -> dict[str, Any]:
    return {
        "kind": "routing",
        "hypothesis": "prefix-aware routing lowers p95 TTFT under cache pressure",
        "prediction": {"metric": "p95_ttft_ms", "contrast": ["sticky", "rr"],
                       "direction": "lower", "threshold_pct": 15,
                       "condition": {"workload": "uniform", "rate": 1.0}},
        "design": {
            "arms": [{"name": "rr", "strategy": "round_robin"},
                     {"name": "sticky", "strategy": "prefix_aware"}],
            "aa": "rr", "workloads": [{"name": "uniform"}], "prefixes_kv_multiple": 1.5,
            "prefix_tokens": 128, "suffix_tokens": 8, "output_tokens": 4,
            "kv_blocks_per_replica": 64, "capacity_rps": 20, "rates": [1.0],
            "requests_per_cell": 30, "warmup_s": 0.5, "blocks": 2, "seed": 7, **design,
        },
        "environment": {"model": "stub-model", "vllm_version": "0.26.0", "gpus": 2,
                        "max_model_len": 4096},
        "validity": {"max_error_pct": 1, "max_rate_deviation_pct": 25, "max_invalid_blocks": 0},
    }


def synthetic_bundle(
    root: Path, raw_spec: dict[str, Any], effect_pct: float = 0.0, *,
    blocks: range | None = None, target: str = "kaggle", noise: float = 0.01,
    extra_files: dict[str, bytes] | None = None, saturated_rate: float | None = None,
) -> Path:
    """A finished bundle whose treatment arm is `effect_pct` faster than the others."""
    spec = parse_spec(raw_spec)
    blocks = range(spec.design.blocks) if blocks is None else blocks
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / "bundle.tmp-synthetic"
    tmp.mkdir()
    rng = random.Random(f"{effect_pct}:{blocks}")
    cells, requests = [], []
    for block in blocks:
        for workload, rate, arm, aa in expected_cells(spec):
            name = cell_name(workload, rate, arm, aa)
            faster = effect_pct if arm == spec.prediction.contrast[0] else 0.0
            base = 100 * (1 - faster / 100) * rng.gauss(1, noise)
            if rate == saturated_rate:
                base *= 10
            cells.append({"block": block, "cell": name, "workload": workload, "rate": rate,
                          "arm": arm, "aa": aa, "reset_verified": True, "queries": 1000,
                          "hits": 100})
            requests += [{"block": block, "cell": name, "idx": i, "warmup": False, "ok": True,
                          "sched_s": i / 10, "sent_s": i / 10, "ttft_ms": base + i % 5,
                          "latency_ms": base + 20 + i % 5}
                         for i in range(spec.design.requests_per_cell)]
    manifest = {
        "bundle_version": bundle.BUNDLE_VERSION, "spec": spec.model_dump(mode="json"),
        "spec_hash": spec_hash(spec), "target": target, "gpus": ["T4", "T4"],
        "created": time.time(), "git": {"sha": "0" * 40, "dirty": False},
        "replicas": [{"block": b, "replica": i, "gpu": i, "num_gpu_blocks": 64,
                      "block_size": 16} for b in blocks for i in (0, 1)],
        "resolved_workload": {"prefix_count": 12},
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    bundle.append_jsonl(tmp / "cells.jsonl", cells)
    bundle.append_jsonl(tmp / "requests.jsonl", requests)
    bundle.append_jsonl(tmp / "engine_metrics.jsonl", [])
    for name, data in (extra_files or {}).items():
        (tmp / name).write_bytes(data)
    return bundle.finalize(tmp)


def calibrate(client: Any, root: Path, raw_spec: dict[str, Any]) -> dict[str, Any]:
    """Freeze and import a round-robin calibration that finds `raw_spec`'s capacity, and return
    the spec pointing at it. `client` is a Lab TestClient."""
    design = raw_spec["design"]
    capacity = design["capacity_rps"]
    cal = {**raw_spec, "design": {
        **design, "arms": [{"name": n, "strategy": "round_robin"} for n in ("rr", "copy")],
        "aa": "rr", "workloads": [{"name": "uniform"}], "capacity_rps": 1,
        "rates": [capacity, 2 * capacity], "blocks": 5}}
    cal["prediction"] = {**raw_spec["prediction"], "contrast": ["copy", "rr"],
                         "condition": {"workload": "uniform", "rate": capacity}}
    new = client.post("/api/experiments", json={"spec": cal}).json()
    assert client.post(f"/api/experiments/{new['id']}/freeze").status_code == 200
    final = synthetic_bundle(root / "calibration", cal, saturated_rate=2 * capacity)
    imported = client.post("/api/bundles", content=zipped(final))
    assert imported.status_code == 201, imported.text
    reference = imported.json()["bundle_hash"]
    return {**raw_spec, "design": {**design, "calibration_bundle": reference}}


def zipped(directory: Path) -> bytes:
    target = directory.with_suffix(".zip")
    with zipfile.ZipFile(target, "w") as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(directory).as_posix())
    return target.read_bytes()
