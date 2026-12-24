"""Bundle import. Everything in a bundle is untrusted until it passes every check here."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lab import bundle
from lab.analyze import cell_name, expected_cells
from lab.db import Database
from lab.spec import EvalSpec, RoutingSpec, parse_spec, spec_hash, trial_seed
from report import UNSCORED

MAX_ZIP_BYTES = 200 * 1024 * 1024
MAX_UNPACKED_BYTES = 1024 * 1024 * 1024
MAX_FILES = 1000
CLOCK_SKEW_S = 300  # between the runner's host and the Lab's


class ImportRejected(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def _invalid(message: str) -> ImportRejected:
    return ImportRejected(422, "invalid_bundle", message)


class _Row(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False, strict=True)


class _Replica(_Row):
    block: int
    replica: int
    gpu: int | None
    num_gpu_blocks: int
    block_size: int


class _ArmServer(_Row):
    arm: str
    gpu: int
    model: str
    revision: str
    tokenizer_sha256: str
    vllm_version: str
    args: list[str]


class _Manifest(_Row):
    bundle_version: int
    spec: dict[str, Any]
    spec_hash: str
    target: str
    created: float
    git: dict[str, Any]
    gpus: list[str]
    replicas: list[_Replica]
    arm_servers: list[_ArmServer] = Field(default_factory=list)
    resolved_workload: dict[str, Any]


class _Cell(_Row):
    block: int
    cell: str
    workload: str
    rate: float
    arm: str
    aa: bool
    reset_verified: bool
    queries: float
    hits: float


class _Request(_Row):
    block: int
    cell: str
    idx: int
    warmup: bool
    ok: bool
    sched_s: float
    sent_s: float
    ttft_ms: float | None
    latency_ms: float | None


class _Snapshot(_Row):
    block: int
    cell: str


class _Trial(_Row):
    arm: str
    task: str
    trial: int
    attempt: int
    seed: int | None = None
    run_id: str | None = None
    status: str
    scored: bool
    passed_strict: bool | None = None
    passed_normalized: bool | None = None
    grader_version: str | None = None
    tags: list[str] = Field(default_factory=list)
    final_text: str | None = None


def _extract(zip_path: Path, dest: Path) -> None:
    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = [i for i in archive.infolist() if not i.is_dir()]
            if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
                raise ImportRejected(413, "too_large", "bundle is too large when unpacked")
            for info in infos:
                name = PurePosixPath(info.filename)
                # Zip-slip: no absolute paths, parent segments, drives, backslashes or symlinks.
                if (name.is_absolute() or ".." in name.parts or "\\" in info.filename
                        or ":" in info.filename or stat.S_ISLNK(info.external_attr >> 16)):
                    raise _invalid(f"unsafe path in zip: {info.filename!r}")
                target = dest.joinpath(*name.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open("wb") as sink:
                    shutil.copyfileobj(source, sink)  # zipfile stops at the declared file_size
    except (zipfile.BadZipFile, OSError, EOFError) as exc:
        raise _invalid(f"cannot read zip: {exc}") from exc
    # Accept both "files at the root" and "one bundle-<hash>/ folder".
    entries = list(dest.iterdir())
    if len(entries) == 1 and entries[0].is_dir() and entries[0].name.startswith("bundle-"):
        for child in list(entries[0].iterdir()):
            child.rename(dest / child.name)
        entries[0].rmdir()


def _classify(manifest: _Manifest, spec: Any) -> str:
    """Decision 7: a routing verdict needs two GPUs, an eval verdict needs model servers the runner
    launched itself. Stubs and runs of uncommitted code are always exploratory."""
    if manifest.git.get("dirty", True) or not manifest.git.get("sha"):
        return "exploratory"
    if isinstance(spec, EvalSpec):
        served = {s.arm: (s.model, s.revision, s.vllm_version.split("+")[0])
                  for s in manifest.arm_servers}
        launched = spec.serving is not None and bool(manifest.gpus) and all(
            a.endpoint is None
            and served.get(a.name) == (a.model, a.revision, spec.serving.vllm_version)
            for a in spec.arms)
        return "primary" if manifest.target in ("local", "kaggle") and launched else "exploratory"
    two_gpus = len(manifest.gpus) >= 2 and {r.gpu for r in manifest.replicas} >= {0, 1}
    return "primary" if manifest.target in ("local", "kaggle") and two_gpus else "exploratory"


def _parse(root: Path) -> tuple[_Manifest, list, list, list, list]:
    try:
        manifest = _Manifest.model_validate(json.loads((root / "manifest.json").read_text("utf-8")))
        if manifest.bundle_version != bundle.BUNDLE_VERSION:
            raise _invalid(f"unsupported bundle_version {manifest.bundle_version}")

        def rows(name: str, model: type[_Row], required: bool = True) -> list:
            path = root / name
            if not required and not path.exists():
                return []
            return [model.model_validate(r) for r in bundle.read_jsonl(path)]

        return (manifest, rows("cells.jsonl", _Cell), rows("requests.jsonl", _Request),
                rows("engine_metrics.jsonl", _Snapshot),
                rows("eval_trials.jsonl", _Trial, required=False))
    except (OSError, ValueError, ValidationError) as exc:
        raise _invalid(f"schema: {str(exc)[:800]}") from exc


def _check_design(spec: RoutingSpec, cells: list[_Cell], requests: list[_Request]) -> None:
    """Reject rows the frozen design does not contain."""
    designed = {(cell_name(*c), *c) for c in expected_cells(spec)}
    seen = set()
    for c in cells:
        if (c.cell, c.workload, c.rate, c.arm, c.aa) not in designed:
            raise _invalid(f"cell {c.cell!r} is not in the design")
        if not 0 <= c.block < spec.design.blocks:
            raise _invalid(f"block {c.block} is not in the design")
        if (c.block, c.cell) in seen:
            raise _invalid(f"cell {c.cell!r} repeats in block {c.block}")
        seen.add((c.block, c.cell))
    keys = [(r.block, r.cell, r.idx) for r in requests]
    if len(set(keys)) != len(keys) or any((b, c) not in seen for b, c, _ in keys):
        raise _invalid("requests are duplicated or belong to no cell")


def _check_trials(spec: EvalSpec, cells: list, requests: list, trials: list[_Trial]) -> None:
    """Reject rows the frozen design does not contain."""
    if cells or requests:
        raise _invalid("an eval bundle has no routing cells")
    arms = {a.name for a in spec.arms}
    seen = set()
    for t in trials:
        key = (t.arm, t.task, t.trial)
        if t.arm not in arms or t.task not in spec.tasks or not 0 <= t.trial < spec.k:
            raise _invalid(f"trial {key} is not in the design")
        if key in seen:
            raise _invalid(f"trial {key} repeats")
        seen.add(key)
        if t.seed != (trial_seed(spec, t.task, t.trial)
                      if next(a for a in spec.arms if a.name == t.arm).send_seed else None):
            raise _invalid(f"trial {key} did not use the preregistered seed")
        if t.grader_version != spec.grader_version:
            raise _invalid(f"trial {key} was graded by version {t.grader_version!r}")
        verdicts = (t.passed_strict, t.passed_normalized)
        scored = t.status not in UNSCORED
        if t.scored != scored or any((v is None) == scored for v in verdicts):
            raise _invalid(f"trial {key}: status, scored and passed disagree")


def _spec_of(manifest: _Manifest) -> tuple[Any, str]:
    try:
        spec = parse_spec(manifest.spec)
    except ValidationError as exc:
        raise _invalid(f"manifest.spec: {str(exc)[:800]}") from exc
    digest = spec_hash(spec)
    if digest != manifest.spec_hash:
        raise ImportRejected(422, "spec_mismatch", "manifest.spec does not match its spec_hash")
    return spec, digest


def _store(db: Database, artifacts: Path, staged: Path, digest: str) -> tuple[int, dict]:
    manifest, cells, requests, snapshots, trials = _parse(staged)
    spec, frozen_hash = _spec_of(manifest)
    if isinstance(spec, RoutingSpec):
        _check_design(spec, cells, requests)
    else:
        _check_trials(spec, cells, requests, trials)
    final = artifacts / digest
    moved = False
    try:
        with db.transaction() as conn:
            done = conn.execute("SELECT experiment_id, class FROM bundles WHERE hash=?",
                                (digest,)).fetchone()
            if done:
                return 200, {"bundle_hash": digest, "experiment_id": done["experiment_id"],
                             "class": done["class"]}
            row = conn.execute(
                "SELECT id, frozen_at FROM experiments WHERE spec_hash=? AND status != 'draft'",
                (frozen_hash,)).fetchone()
            if row is None:
                raise ImportRejected(422, "spec_mismatch",
                                     "no frozen experiment has this spec_hash",
                                     {"spec_hash": frozen_hash})
            if manifest.created < row["frozen_at"] - CLOCK_SKEW_S:
                raise ImportRejected(422, "ran_before_freeze",
                                     "this run started before the spec was frozen")
            experiment, kind_class = row["id"], _classify(manifest, spec)
            stored = {(r["arm"], r["task"], r["trial"]) for r in conn.execute(
                "SELECT arm, task, trial FROM eval_trials JOIN bundles ON hash = bundle_hash"
                " WHERE experiment_id=?", (experiment,))}
            repeats = sorted(stored & {(t.arm, t.task, t.trial) for t in trials})
            if repeats:
                raise ImportRejected(409, "block_conflict", "these trials were already imported",
                                     {"trials": repeats[:20]})
            taken = {(r["block"], r["cell"]) for r in conn.execute(
                "SELECT block, cell FROM cells WHERE experiment_id=?", (experiment,))}
            clashes = sorted(taken & {(c.block, c.cell) for c in cells})
            if clashes:
                raise ImportRejected(409, "block_conflict", "these blocks were already imported",
                                     {"cells": clashes[:20]})
            conn.execute(
                "INSERT INTO bundles VALUES (?,?,?,?,?,?)",
                (digest, experiment, frozen_hash, kind_class,
                 manifest.model_dump_json(), time.time()))
            conn.executemany(
                "INSERT INTO cells VALUES (?,?,?,?,?)",
                [(digest, experiment, c.block, c.cell, c.model_dump_json()) for c in cells])
            conn.executemany(
                "INSERT INTO requests VALUES (?,?,?,?,?)",
                [(digest, r.block, r.cell, r.idx, r.model_dump_json()) for r in requests])
            conn.executemany(
                "INSERT INTO engine_snapshots VALUES (?,?,?)",
                [(digest, i, s.model_dump_json()) for i, s in enumerate(snapshots)])
            conn.executemany(
                "INSERT INTO eval_trials VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(digest, t.arm, t.task, t.trial, t.attempt, t.seed, t.run_id, t.status, t.scored,
                  t.passed_strict, t.passed_normalized, t.grader_version, json.dumps(t.tags),
                  t.final_text) for t in trials])
            # Inside the transaction: a failed move rolls the rows back.
            if final.exists():
                shutil.rmtree(final)  # left by an import that died before committing
            os.rename(staged, final)
            moved = True
    except BaseException:
        if moved:
            shutil.rmtree(final, ignore_errors=True)
        raise
    return 201, {"bundle_hash": digest, "experiment_id": experiment, "class": kind_class}


def import_bundle(db: Database, artifacts: Path, source: Path) -> tuple[int, dict]:
    """Import a bundle zip or directory. Returns (201, info) or (200, info) if already imported."""
    artifacts.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=artifacts))
    try:
        staged = staging / "bundle"
        if source.is_dir():
            shutil.copytree(source, staged, symlinks=True)
            if any(p.is_symlink() for p in staged.rglob("*")):
                raise _invalid("bundle contains symlinks")
        else:
            staged.mkdir()
            _extract(source, staged)
        try:
            digest = bundle.verify(staged)
        except (bundle.BundleError, UnicodeDecodeError, OSError) as exc:
            raise ImportRejected(422, "checksum_mismatch", str(exc)) from exc
        return _store(db, artifacts, staged, digest)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
