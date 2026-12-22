"""Guards on what may count as evidence."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from lab import bundle, runner
from lab.capacity import reference_problem
from lab.db import Database
from lab.importer import ImportRejected, _Manifest, _classify, import_bundle
from lab.jobs import Jobs, _events
from lab.spec import canonical, parse_spec, spec_hash
from lab.testdata import routing_spec, synthetic_bundle


def test_a_run_started_before_the_freeze_is_refused(tmp_path: Path):
    spec = parse_spec(routing_spec())
    final = synthetic_bundle(tmp_path / "a", routing_spec())
    db = Database(tmp_path / "lab.db")
    with db.transaction() as conn:
        conn.execute("INSERT INTO experiments (kind, status, spec_json, spec_hash, created_at,"
                     " frozen_at) VALUES ('routing','frozen',?,?,0,?)",
                     (canonical(spec), spec_hash(spec), 4e9))
    with pytest.raises(ImportRejected) as refused:
        import_bundle(db, tmp_path / "artifacts", final)
    assert refused.value.code == "ran_before_freeze"


def test_uncommitted_code_cannot_decide():
    spec = parse_spec(routing_spec())
    fields = {"bundle_version": 1, "spec": {}, "spec_hash": "h", "target": "kaggle",
              "created": 0.0, "gpus": ["T4", "T4"], "resolved_workload": {},
              "replicas": [{"block": 0, "replica": i, "gpu": i, "num_gpu_blocks": 64,
                            "block_size": 16} for i in (0, 1)]}
    clean = _Manifest.model_validate({**fields, "git": {"sha": "a", "dirty": False}})
    dirty = _Manifest.model_validate({**fields, "git": {"sha": "a", "dirty": True}})
    assert _classify(clean, spec) == "primary"
    assert _classify(dirty, spec) == "exploratory"


def test_calibration_reference_must_prove_the_claimed_capacity(tmp_path: Path):
    rr = [{"name": "rr", "strategy": "round_robin"}, {"name": "copy", "strategy": "round_robin"}]
    raw = routing_spec(arms=rr, rates=[1.0, 2.0, 4.0], blocks=1, capacity_rps=20)
    raw["prediction"]["contrast"] = ["copy", "rr"]
    flat = synthetic_bundle(tmp_path / "cal", raw)  # latency never grows: no limit found
    main = parse_spec(routing_spec(capacity_rps=40))

    assert "never found" in reference_problem(main, flat, "primary")
    assert "exploratory" in reference_problem(main, flat, "exploratory")

    rows = bundle.read_jsonl(flat / "requests.jsonl")
    for row in rows:
        if "|4|" in row["cell"]:
            row["ttft_ms"] *= 10
    tmp = tmp_path / "bundle.tmp-x"
    tmp.mkdir()
    for name in ("manifest.json", "cells.jsonl"):
        (tmp / name).write_bytes((flat / name).read_bytes())
    bundle.append_jsonl(tmp / "requests.jsonl", rows)
    saturated = bundle.finalize(tmp)

    assert reference_problem(main, saturated, "primary") is None
    wrong = parse_spec(routing_spec(capacity_rps=80))
    assert "not 80" in reference_problem(wrong, saturated, "primary")


def test_a_torn_progress_line_does_not_stop_startup(tmp_path: Path):
    out = tmp_path / "job"
    out.mkdir()
    (out / "progress.jsonl").write_text('{"event":"block_start"}\n{"event":"ce', encoding="utf-8")
    assert [e["event"] for e in _events(out / "progress.jsonl")] == ["block_start"]

    db = Database(tmp_path / "lab.db")
    with db.transaction() as conn:
        conn.execute("INSERT INTO experiments (kind, spec_json, created_at) VALUES"
                     " ('routing','{}',0)")
        conn.execute("INSERT INTO jobs (experiment_id, resource, status, idempotency_key,"
                     " out_dir, created_at) VALUES (1,'gpu','running','k',?,0)", (str(out),))
    jobs = Jobs(db, tmp_path)
    jobs.reconcile()
    assert jobs.get(1)["status"] == "abandoned"


def test_password_only_endpoint_is_refused():
    with pytest.raises(ValueError, match="without credentials"):
        parse_spec({"kind": "eval", "hypothesis": "h", "temperature": 0.7, "seed_base": 1,
                    "tasks": ["orders_paid"], "k": 1, "grader_primary": "strict",
                    "grader_version": "2", "infra_retry_max": 0,
                    "arms": [{"name": n, "model": "m", "endpoint": "http://:secret@h/v1"}
                             for n in ("a", "b")],
                    "prediction": {"metric": "pass_at_1", "contrast": ["a", "b"],
                                   "direction": "higher", "threshold_points": 1}})


def test_busy_gpus_stop_the_run(monkeypatch):
    monkeypatch.setattr(runner.smoke, "_smi", lambda query: ["123, 4000"])
    with pytest.raises(runner.ValidityAbort, match="still busy"):
        runner._wait_gpus_idle(timeout_s=0)


@pytest.mark.skipif(sys.platform != "linux", reason="walks /proc; vLLM runs on Linux only")
def test_stopping_a_server_also_kills_its_workers(tmp_path: Path):
    pid_file = tmp_path / "pid"
    parent = subprocess.Popen([sys.executable, "-c", (
        "import subprocess, sys, time, pathlib\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        "time.sleep(60)")])
    while not (pid_file.exists() and pid_file.read_text()):
        time.sleep(0.05)
    worker = Path(f"/proc/{pid_file.read_text()}/status")

    runner._stop([parent])

    deadline = time.monotonic() + 5
    while worker.exists() and "State:\tZ" not in worker.read_text():
        assert time.monotonic() < deadline, "the worker outlived its server"
        time.sleep(0.05)
