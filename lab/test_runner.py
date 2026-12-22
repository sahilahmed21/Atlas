"""S2 acceptance: the runner against stub replicas (fake /metrics) and the real gateway."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from lab import bundle, runner
from lab.analyze import analyze
from lab.testdata import free_port, routing_spec


def _run(tmp_path: Path, spec: dict, *extra: str) -> tuple[int, Path]:
    spec_file, out = tmp_path / "spec.json", tmp_path / "out"
    spec_file.write_text(json.dumps(spec), encoding="utf-8")
    ports = [str(free_port()) for _ in range(3)]
    code = runner.main(["run", "--spec", str(spec_file), "--out", str(out), "--target", "stub",
                        "--allow-dirty", "--gateway-port", ports[0],
                        "--replica-ports", ports[1], ports[2], *extra])
    return code, out


def test_stub_run_writes_a_verifiable_bundle_with_quiet_aa(tmp_path: Path):
    # 400 ms puts the 5% A/A bound at 20 ms; a loaded host has shown 12 ms of jitter.
    code, out = _run(tmp_path, routing_spec(), "--stub-ttft-ms", "400")

    assert code == 0, (out / "progress.jsonl").read_text()
    (final,) = out.glob("bundle-*")
    assert bundle.verify(final) == final.name.removeprefix("bundle-")
    assert not list(out.glob("bundle.tmp-*"))

    manifest = json.loads((final / "manifest.json").read_text())
    assert [r["block_size"] for r in manifest["replicas"]] == [16] * 4  # 2 replicas x 2 blocks
    assert manifest["resolved_workload"]["prefix_count"] == 12  # 1.5 x 64 blocks x 16 / 128
    cells = bundle.read_jsonl(final / "cells.jsonl")
    assert all(c["reset_verified"] and c["queries"] > 0 for c in cells)
    requests = bundle.read_jsonl(final / "requests.jsonl")
    assert {r["worker_id"] for r in requests} == {"worker-a", "worker-b"}
    assert "sk-" not in (final / "manifest.json").read_text()

    spec = runner.parse_spec(manifest["spec"])
    result = analyze(spec, {
        "bundles": [{"hash": "h", "class": "exploratory", "manifest": manifest}],
        "cells": [{**c, "bundle": "h"} for c in cells],
        "requests": [{**r, "bundle": "h"} for r in requests],
    })
    aa = result["aa_band"]["p50_ttft_ms"]["diffs"]
    assert len(aa) == 2 and all(abs(d) <= 5 for d in aa), aa
    assert result["verdict"] == "INCONCLUSIVE"  # stub evidence can never decide
    assert all(c["valid"] for c in result["cells"]), result["validity"]

    (final / "cells.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="checksum mismatch"):
        bundle.verify(final)


def test_crash_leaves_no_complete_marker(tmp_path: Path, monkeypatch):
    real, calls = runner.run_cell, []

    def dies_on_second_cell(*args):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("boom")
        return real(*args)

    monkeypatch.setattr(runner, "run_cell", dies_on_second_cell)
    code, out = _run(tmp_path, routing_spec())

    assert code == 1
    (partial,) = out.glob("bundle.tmp-*")  # partial evidence and logs are left for inspection
    assert (partial / "logs" / "gateway.log").is_file()
    assert not list(out.rglob("COMPLETE")) and not list(out.glob("bundle-*"))


def test_invalid_blocks_abort_without_a_bundle(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runner, "_reset_and_verify", lambda *_: False)
    code, out = _run(tmp_path, routing_spec())

    assert code == 3
    assert not list(out.rglob("COMPLETE"))


def test_busy_port_fails_preflight(tmp_path: Path):
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps(routing_spec()), encoding="utf-8")
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        code = runner.main(["run", "--spec", str(spec_file), "--out", str(tmp_path / "out"),
                            "--target", "stub", "--allow-dirty",
                            "--gateway-port", str(busy.getsockname()[1])])

    assert code == 2
    assert "already in use" in (tmp_path / "out" / "progress.jsonl").read_text()
    assert not list((tmp_path / "out").glob("bundle*"))


def test_dirty_tree_and_bad_block_range_fail_preflight(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runner, "_git", lambda: {"sha": "x", "dirty": True})
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps(routing_spec()), encoding="utf-8")
    base = ["run", "--spec", str(spec_file), "--out", str(tmp_path / "out"), "--target", "stub"]

    assert runner.main(base) == 2
    assert runner.main([*base, "--allow-dirty", "--blocks", "5-9"]) == 2
