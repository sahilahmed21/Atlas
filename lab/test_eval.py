"""S6 acceptance: eval run -> bundle -> import -> analysis -> run inspector, on the scripted model.

Scripted-model evidence tests the pipeline only; it says nothing about any real model.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from lab import bundle, runner, schemas
from lab.analyze_eval import analyze
from lab.api import create_app
from lab.importer import _classify, _Manifest
from lab.spec import parse_spec, spec_hash, trial_seed
from lab.testdata import free_port, zipped
from tasks import GRADER_VERSION

TASKS = ["total_orders", "max_order", "customers_in_north"]


def eval_spec(**changes) -> dict:
    return {
        "kind": "eval", "hypothesis": "the candidate is less reliable",
        "arms": [{"name": "base", "endpoint": "http://127.0.0.1:1/v1", "model": "stub-model"},
                 {"name": "cand", "endpoint": "http://127.0.0.1:2/v1", "model": "stub-model"}],
        "temperature": 0.7, "seed_base": 100, "tasks": TASKS, "k": 3,
        "grader_primary": "normalized", "grader_version": GRADER_VERSION, "infra_retry_max": 1,
        "prediction": {"metric": "pass_hat_k", "contrast": ["cand", "base"],
                       "direction": "lower", "threshold_points": 20},
        **changes,
    }


def test_stub_eval_run_imports_and_is_never_decisive(tmp_path: Path):
    spec_file, out = tmp_path / "spec.json", tmp_path / "out"
    spec_file.write_text(json.dumps(eval_spec()), encoding="utf-8")
    code = runner.main(["run", "--spec", str(spec_file), "--out", str(out), "--target", "stub",
                        "--allow-dirty", "--gateway-port", str(free_port()),
                        "--replica-ports", str(free_port()), str(free_port()),
                        "--stub-q", "1.0", "0.0"])
    assert code == 0, (out / "progress.jsonl").read_text()
    (final,) = out.glob("bundle-*")
    bundle.verify(final)
    trials = bundle.read_jsonl(final / "eval_trials.jsonl")
    assert len(trials) == 2 * 3 * 3
    spec = parse_spec(eval_spec())
    assert all(t["seed"] == trial_seed(spec, t["task"], t["trial"]) for t in trials)

    with TestClient(create_app(tmp_path / "data"), base_url="http://127.0.0.1") as client:
        exp = client.post("/api/experiments", json={"spec": eval_spec()}).json()
        assert client.post(f"/api/experiments/{exp['id']}/freeze").status_code == 200
        imported = client.post("/api/bundles", content=zipped(final))
        assert imported.status_code == 201, imported.text
        assert imported.json()["class"] == "exploratory"

        result = client.get(f"/api/experiments/{exp['id']}/analysis").json()
        schemas.EvalAnalysis.model_validate(result)  # the UI types are generated from it
        arms = {a["arm"]: a for a in result["arms"]}
        assert arms["base"]["normalized"]["pass_hat_k"]["mean"] == 1
        assert arms["cand"]["normalized"]["pass_hat_k"]["mean"] == 0
        assert result["contrast"]["delta_points"] == -100
        assert result["verdict"] == "INCONCLUSIVE"
        assert not [g for g in result["gates"] if g["passed"]]

        run_id = next(t["run_id"] for t in result["trials"] if t["arm"] == "base")
        url = f"/api/bundles/{imported.json()['bundle_hash']}/runs/{run_id}"
        assert "message" not in client.get(url).json()["steps"][0]
        run = client.get(url, params={"content": True}).json()
        schemas.Run.model_validate(run)
        steps = run["steps"]
        assert steps[0]["message"]["tool_calls"][0]["name"] == "run_sql"
        assert steps[1]["tool_results"] and "ANSWER" in steps[1]["message"]["content"]


def _rows(cand_passes: bool, *, unscored: frozenset = frozenset()) -> dict:
    spec = parse_spec(eval_spec())
    trials = []
    for arm in ("base", "cand"):
        for task in TASKS:
            for trial in range(spec.k):
                passed = arm == "base" or cand_passes
                infra = (arm, task, trial) in unscored
                trials.append({
                    "bundle": "h", "arm": arm, "task": task, "trial": trial, "attempt": 0,
                    "seed": trial_seed(spec, task, trial), "run_id": "r", "tags": [],
                    "status": "client_timeout" if infra else "answered", "scored": not infra,
                    "passed_strict": None if infra else passed,
                    "passed_normalized": None if infra else passed, "final_text": "x"})
    manifest = {"target": "local", "resolved_workload": {}}
    return {"bundles": [{"hash": "h", "class": "primary", "manifest": manifest}], "trials": trials}


def test_verdicts():
    spec = parse_spec(eval_spec())
    assert analyze(spec, _rows(False))["verdict"] == "CONFIRMED"
    assert analyze(spec, _rows(True))["verdict"] == "INCONCLUSIVE"  # no difference at all
    missing = _rows(False, unscored=frozenset({("cand", "max_order", 0)}))
    skipped = analyze(spec, missing)
    assert skipped["verdict"] == "INVALID" and skipped["gates"][0]["skipped"] == ["max_order"]
    assert analyze(parse_spec(eval_spec(max_skipped_tasks=1)), missing)["verdict"] == "CONFIRMED"


def test_freeze_refuses_unknown_tasks_and_grader(tmp_path: Path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        for spec in (eval_spec(tasks=["nope"]), eval_spec(grader_version="0")):
            exp = client.post("/api/experiments", json={"spec": spec}).json()
            refused = client.post(f"/api/experiments/{exp['id']}/freeze")
            assert refused.json()["error"]["code"] == "invalid_spec"
        cold = client.post("/api/experiments", json={"spec": eval_spec(temperature=0)})
        assert cold.status_code == 422


def test_import_rejects_a_trial_with_the_wrong_seed(tmp_path: Path):
    spec = parse_spec(eval_spec())
    rows = [{**r, "grader_version": GRADER_VERSION} for r in _rows(True)["trials"]]
    rows[0]["seed"] += 1
    root = tmp_path / "bundle.tmp-x"
    root.mkdir()
    for name in ("cells.jsonl", "requests.jsonl", "engine_metrics.jsonl"):
        (root / name).touch()
    bundle.append_jsonl(root / "eval_trials.jsonl", rows)
    (root / "manifest.json").write_text(json.dumps({
        "created": 4e9, "git": {"sha": "0" * 40, "dirty": False},
        "bundle_version": 1, "spec": spec.model_dump(mode="json"), "spec_hash": spec_hash(spec),
        "target": "local", "gpus": [], "replicas": [], "resolved_workload": {}}), encoding="utf-8")
    final = bundle.finalize(root)
    with TestClient(create_app(tmp_path / "data"), base_url="http://127.0.0.1") as client:
        exp = client.post("/api/experiments", json={"spec": eval_spec()}).json()
        client.post(f"/api/experiments/{exp['id']}/freeze")
        refused = client.post("/api/bundles", content=zipped(final))
    assert refused.status_code == 422 and "seed" in refused.json()["error"]["message"]


def launched_spec() -> dict:
    """Arms the runner starts itself."""
    arms = [{"name": n, "model": "stub-model", "revision": "a" * 40} for n in ("base", "cand")]
    return eval_spec(arms=arms, serving={"vllm_version": "0.26.0", "max_model_len": 4096})


def test_the_runner_launches_and_identifies_eval_servers(tmp_path: Path, monkeypatch):
    """Everything but vLLM and nvidia-smi is real: the stub stands in for `vllm serve`."""
    def stub_cmd(spec, arm, port):
        return [sys.executable, str(runner.ROOT / "lab/stub_worker.py"), "--port", str(port),
                "--model", arm.model, "--version", "0.26.0", "--ttft-ms", "0",
                "--scripted-q", "1.0"]

    monkeypatch.setattr(runner, "_eval_server_cmd", stub_cmd)
    monkeypatch.setattr(runner, "_tokenizer_sha256", lambda model, revision: "t" * 64)
    monkeypatch.setattr(runner.smoke, "_smi",
                        lambda query: ["T4, 550"] if query.startswith("gpu=") else [])
    spec_file, out = tmp_path / "spec.json", tmp_path / "out"
    spec_file.write_text(json.dumps(launched_spec()), encoding="utf-8")
    code = runner.main(["run", "--spec", str(spec_file), "--out", str(out), "--allow-dirty",
                        "--gateway-port", str(free_port()),
                        "--replica-ports", str(free_port()), str(free_port())])
    assert code == 0, (out / "progress.jsonl").read_text()
    (final,) = out.glob("bundle-*")
    manifest = _Manifest.model_validate(json.loads((final / "manifest.json").read_text("utf-8")))
    assert [(s.arm, s.tokenizer_sha256) for s in manifest.arm_servers] == [
        ("base", "t" * 64), ("cand", "t" * 64)]
    trials = bundle.read_jsonl(final / "eval_trials.jsonl")
    assert len(trials) == 2 * 3 * 3 and all(t["passed_normalized"] for t in trials)

    spec = parse_spec(launched_spec())
    clean = manifest.model_copy(update={"git": {"sha": "a", "dirty": False}})
    assert _classify(clean, spec) == "primary"
    # An endpoint arm, or a server record that does not match the spec, can decide nothing.
    assert _classify(clean, parse_spec(eval_spec())) == "exploratory"
    assert _classify(clean.model_copy(update={"arm_servers": []}), spec) == "exploratory"
    other = [s.model_copy(update={"revision": "b" * 40}) for s in clean.arm_servers]
    assert _classify(clean.model_copy(update={"arm_servers": other}), spec) == "exploratory"


def test_a_key_name_needs_an_https_endpoint():
    import pytest
    from pydantic import ValidationError

    from lab.spec import EvalArm

    arm = {"name": "a", "model": "m", "api_key_env": "X_API_KEY"}
    assert EvalArm(**arm, endpoint="https://example.com/v1").api_key_env == "X_API_KEY"
    for bad in ({**arm, "endpoint": "http://example.com/v1"}, arm,
                {**arm, "api_key_env": "HOME", "endpoint": "https://example.com/v1"}):
        with pytest.raises(ValidationError):
            EvalArm(**bad)
