"""Lab runner: preflight, servers, load, /metrics scrapes, bundle. Never touches lab.db.

Exit codes: 0 complete, 1 crash, 2 preflight failure, 3 validity abort, 130 cancelled.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import json
import os
import random
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import s0_gpu_smoke as smoke  # noqa: E402 - shared launch, reset-probe and counter helpers

from lab import bundle  # noqa: E402
from lab.analyze import cell_name, cell_problems, cell_summary, expected_cells  # noqa: E402
from lab.loadgen import plan, run_load  # noqa: E402
from lab.locks import hold_lock  # noqa: E402
from lab.spec import (  # noqa: E402
    EvalSpec,
    RoutingSpec,
    eval_problems,
    parse_spec,
    spec_hash,
)

import dataset  # noqa: E402 - evals/, on sys.path through the lab package
from harness import CLIENT_TIMEOUT  # noqa: E402
from runner import run_eval  # noqa: E402 - evals/runner.py, not this module
from sql_tool import SqlTool  # noqa: E402
from tasks import TASKS  # noqa: E402

RUNNER_VERSION = "1"
GATEWAY_DIRS = ("platform/gateway", "platform/tenant", "platform/registry", "platform/router",
                "platform/observability", "platform/recorder", "workers")
WORDS = ("the of and to in is on that for with as it at by from or an be this have not are but "
         "one all we can their has time will if more when out so about up them some into").split()


class PreflightError(RuntimeError):
    pass


class ValidityAbort(RuntimeError):
    pass


def _git() -> dict[str, Any]:
    def run_git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                              check=True).stdout.strip()

    try:
        return {"sha": run_git("rev-parse", "HEAD"),
                "dirty": bool(run_git("status", "--porcelain"))}
    except (OSError, subprocess.CalledProcessError):
        return {"sha": None, "dirty": True}


def _tokenizer_sha256(model: str, revision: str | None) -> str:
    from huggingface_hub import hf_hub_download  # installed with vLLM

    path = hf_hub_download(model, "tokenizer.json", revision=revision)
    return bundle.file_sha256(Path(path))


def preflight(spec: RoutingSpec, args: argparse.Namespace) -> dict[str, Any]:
    env: dict[str, Any] = {"git": _git(), "gpus": [], "driver": None, "foreign_processes": [],
                           "tokenizer_sha256": None, "replica_gpus": [None, None]}
    if env["git"]["dirty"] and not args.allow_dirty:
        raise PreflightError("working tree is dirty; commit or pass --allow-dirty")
    ports = [args.gateway_port, *args.replica_ports]
    if len(set(ports)) != len(ports):
        raise PreflightError(f"ports must differ: {ports}")
    for port in ports:
        try:
            smoke._require_free(port)
        except AssertionError as exc:
            raise PreflightError(str(exc)) from exc
    if args.target == "stub":
        return env
    try:
        gpus = smoke._smi("gpu=name,driver_version")
        env["foreign_processes"] = smoke._smi("compute-apps=pid,used_memory")
    except (OSError, subprocess.CalledProcessError) as exc:
        raise PreflightError(f"nvidia-smi failed: {exc}") from exc
    need = spec.environment.gpus
    if len(gpus) < need:
        raise PreflightError(f"spec needs {need} GPUs, found {len(gpus)}")
    if env["foreign_processes"]:
        raise PreflightError(f"GPUs are not idle: {env['foreign_processes']}")
    env["driver"] = gpus[0].split(",")[-1].strip()
    env["gpus"] = [g.split(",")[0].strip() for g in gpus][:need]
    env["replica_gpus"] = [0, 1] if need == 2 else [0, 0]
    try:
        env["tokenizer_sha256"] = _tokenizer_sha256(spec.environment.model,
                                                    spec.environment.revision)
    except Exception as exc:  # noqa: BLE001 - without it the model is unidentified
        raise PreflightError(f"cannot hash the tokenizer: {type(exc).__name__}: {exc}") from exc
    return env


def _server_cmd(spec: RoutingSpec, target: str, port: int, shared_gpu: bool,
                stub_ttft_ms: float) -> list[str]:
    e, blocks = spec.environment, spec.design.kv_blocks_per_replica
    if target == "stub":
        return [sys.executable, str(ROOT / "lab/stub_worker.py"), "--port", str(port),
                "--model", e.model, "--kv-blocks", str(blocks), "--version", e.vllm_version,
                "--ttft-ms", str(stub_ttft_ms)]
    cmd = ["vllm", "serve", e.model, "--dtype", "float16", "--host", "127.0.0.1",
           "--port", str(port), "--max-model-len", str(e.max_model_len),
           "--num-gpu-blocks-override", str(blocks), "--enable-prefix-caching",
           "--enable-prompt-tokens-details"]
    if e.revision:
        cmd += ["--revision", e.revision]
    if shared_gpu:
        cmd += ["--gpu-memory-utilization", "0.45"]
    return cmd


def _descendants(pid: int) -> list[int]:
    """Every process under `pid`, from /proc (empty off Linux, where vLLM does not run)."""
    children: dict[int, list[int]] = {}
    for status in Path("/proc").glob("[0-9]*/stat"):
        try:
            parent = int(status.read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue  # exited while we were reading
        children.setdefault(parent, []).append(int(status.parent.name))
    found = list(children.get(pid, []))
    for child in found:  # grows while iterating: breadth-first
        found += children.get(child, [])
    return found


def _wait_gpus_idle(timeout_s: float = 120.0) -> None:
    """The next server must start on empty GPUs, or it measures a smaller, shared one."""
    deadline = time.monotonic() + timeout_s
    while busy := smoke._smi("compute-apps=pid,used_memory"):
        if time.monotonic() > deadline:
            raise ValidityAbort(f"GPUs still busy {timeout_s:.0f}s after stopping servers: {busy}")
        time.sleep(2)


def _stop(procs: list[subprocess.Popen]) -> None:
    # vLLM's engine runs in child processes that can outlive a terminated parent. Collect them
    # while the parent is alive; they stay in the runner's process group for cancel to reach.
    workers = [pid for proc in procs if proc.poll() is None for pid in _descendants(proc.pid)]
    for proc in procs:
        proc.terminate()
    for proc in procs:
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    for pid in workers:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)
    procs.clear()


def _launch_replicas(spec: RoutingSpec, args: argparse.Namespace, env: dict[str, Any],
                     block: int, logs: Path, procs: list) -> list[dict[str, Any]]:
    replicas = []
    shared = env["replica_gpus"] == [0, 0]
    for i, (port, gpu) in enumerate(zip(args.replica_ports, env["replica_gpus"])):
        smoke._require_free(port)
        cmd = _server_cmd(spec, args.target, port, shared, args.stub_ttft_ms)
        child = dict(os.environ)
        if gpu is not None:
            # Dev mode exposes unsafe routes; these servers only bind loopback.
            child.update(CUDA_VISIBLE_DEVICES=str(gpu), VLLM_SERVER_DEV_MODE="1")
        log = logs / f"block{block}-replica{i}.log"
        proc = smoke._spawn(cmd, child, log)
        procs.append(proc)
        record = {"block": block, "replica": i, "gpu": gpu, "args": cmd, "pid": proc.pid,
                  "started": time.time(), "port": port}
        url = f"http://127.0.0.1:{port}"
        smoke._wait_healthy(proc, f"{url}/health", log, args.start_timeout, poll_s=0.5)
        version = httpx.get(f"{url}/version", timeout=30).raise_for_status().json()["version"]
        if version.split("+")[0] != spec.environment.vllm_version:
            raise PreflightError(f"vLLM {version} != {spec.environment.vllm_version}")
        metrics = httpx.get(f"{url}/metrics", timeout=30).raise_for_status().text
        blocks = spec.design.kv_blocks_per_replica
        line = next((ln for ln in metrics.splitlines()
                     if ln.startswith("vllm:cache_config_info")), "")
        size = line.partition('block_size="')[2].partition('"')[0]
        if f'num_gpu_blocks_override="{blocks}"' not in line or not size.isdigit():
            raise PreflightError(f"replica {i}: KV override/block size not confirmed: {line!r}")
        replicas.append({**record, "num_gpu_blocks": blocks, "block_size": int(size)})
    return replicas


def _build_prefixes(spec: RoutingSpec, url: str, block_size: int) -> tuple[list[str], str, dict]:
    """System prompts and a user suffix sized with the server's own tokenizer."""
    d = spec.design
    count = max(1, round(d.prefixes_kv_multiple * d.kv_blocks_per_replica * block_size
                         / d.prefix_tokens))
    with httpx.Client(base_url=url, timeout=60) as http:
        def tokens(text: str) -> int:
            body = {"model": spec.environment.model, "prompt": text}
            return http.post("/tokenize", json=body).raise_for_status().json()["count"]

        def sized(head: str, target: int) -> tuple[str, int]:
            words = target
            for attempt in range(4):  # converge on this tokenizer's tokens per word
                text = " ".join([head] + [WORDS[i % len(WORDS)] for i in range(words)])
                got = tokens(text)
                if got == target or attempt == 3:
                    break
                words = max(0, words + round((target - got) * max(words, 1) / max(got, 1)))
            return text, got

        first, first_tokens = sized("document 0 :", d.prefix_tokens)
        # The index differs in the first block, so prefixes share no cache block.
        prefixes = [first.replace("document 0 :", f"document {i} :", 1) for i in range(count)]
        suffix, suffix_tokens = sized("question :", d.suffix_tokens)
    resolved = {"prefix_count": count, "prefix_tokens": first_tokens,
                "suffix_tokens": suffix_tokens, "output_tokens": d.output_tokens,
                "kv_tokens_per_replica": d.kv_blocks_per_replica * block_size,
                "rates_rps": [r * d.capacity_rps for r in d.rates]}
    return prefixes, suffix, resolved


@functools.cache
def _scraper() -> httpx.Client:
    # One client: building one blocks for 300+ ms on Windows, while TTFT is being timed.
    return httpx.Client(timeout=30, trust_env=False)


def _scrape(replicas: list[dict], block: int, cell: str) -> list[dict[str, Any]]:
    rows = []
    for r in replicas:
        url = f"http://127.0.0.1:{r['port']}/metrics"
        text = _scraper().get(url).raise_for_status().text
        rows.append({"block": block, "cell": cell, "replica": r["replica"], "t": time.time(),
                     "queries": smoke.counter(text, "vllm:prefix_cache_queries"),
                     "hits": smoke.counter(text, "vllm:prefix_cache_hits")})
    return rows


async def _load_and_sample(
    replicas: list[dict], block: int, cell: str, coro, warmup_s: float
) -> tuple[list, list, list]:
    """Run the load, snapshot the counters when warm-up ends, then sample once a second.
    Returns (request rows, counters at the end of warm-up, samples)."""
    load = asyncio.create_task(coro)
    await asyncio.wait({load}, timeout=warmup_s)
    baseline = await asyncio.to_thread(_scrape, replicas, block, cell)
    samples: list[dict[str, Any]] = []
    while not (await asyncio.wait({load}, timeout=1.0))[0]:
        samples += await asyncio.to_thread(_scrape, replicas, block, cell)
    return load.result(), baseline, samples


def _reset_and_verify(spec: RoutingSpec, replicas: list[dict]) -> bool:
    for r in replicas:
        with httpx.Client(base_url=f"http://127.0.0.1:{r['port']}", timeout=120) as http:
            prompt = f"probe {secrets.token_hex(8)} " + "alpha beta gamma delta " * 100
            try:
                smoke.probe(http, prompt, model=spec.environment.model)
                smoke.check_reset(http, prompt, model=spec.environment.model)
                http.post("/reset_prefix_cache").raise_for_status()  # drop the probe itself
            except (AssertionError, httpx.HTTPError, KeyError, ValueError) as exc:
                print(f"reset probe failed on replica {r['replica']}: {exc}", file=sys.stderr)
                return False
    return True


def _write_gateway_config(spec: RoutingSpec, args: argparse.Namespace, work: Path, key: str) -> None:
    model = spec.environment.model
    workers = [{"id": f"worker-{'ab'[i]}", "model": model,
                "base_url": f"http://127.0.0.1:{port}/v1"}
               for i, port in enumerate(args.replica_ports)]
    tenant = {"id": "lab", "api_key": key, "rpm_limit": 10**9, "allowed_models": [model]}
    (work / "workers.yaml").write_text(yaml.safe_dump({"workers": workers}), encoding="utf-8")
    (work / "tenants.yaml").write_text(yaml.safe_dump({"tenants": [tenant]}), encoding="utf-8")


def _start_gateway(args: argparse.Namespace, work: Path, procs: list, strategy: str,
                   load_margin: int = 0, recorder_db: Path | None = None) -> subprocess.Popen:
    env = {**os.environ,
           "PYTHONPATH": os.pathsep.join(str(ROOT / d) for d in GATEWAY_DIRS),
           "ATLAS_WORKERS": str(work / "workers.yaml"),
           "ATLAS_TENANTS": str(work / "tenants.yaml"),
           "ATLAS_STRATEGY": strategy,
           "ATLAS_PREFIX_LOAD_MARGIN": str(load_margin)}
    env.pop("ATLAS_RECORDER_DB", None)
    if recorder_db is not None:
        env["ATLAS_RECORDER_DB"] = str(recorder_db)
    smoke._require_free(args.gateway_port)
    log = work / "logs" / "gateway.log"
    proc = smoke._spawn([sys.executable, "-m", "uvicorn", "app:create_app_from_env", "--factory",
                         "--host", "127.0.0.1", "--port", str(args.gateway_port),
                         "--log-level", "warning"], env, log)
    procs.append(proc)
    smoke._wait_healthy(proc, f"http://127.0.0.1:{args.gateway_port}/healthz", log, 60, poll_s=0.2)
    return proc


def run_cell(spec: RoutingSpec, args: argparse.Namespace, block: int, cell: tuple,
             replicas: list[dict], prefixes: list[str], suffix: str, work: Path,
             api_key: str, procs: list) -> tuple[dict, list, list]:
    workload_name, rate, arm_name, aa = cell
    d = spec.design
    name = cell_name(*cell)
    arm = next(a for a in d.arms if a.name == arm_name)
    workload = next(w for w in d.workloads if w.name == workload_name)
    reset_ok = _reset_and_verify(spec, replicas)
    # A new gateway per cell so no sticky prefix claims carry over.
    gateway = _start_gateway(args, work, procs, arm.strategy, arm.load_margin)
    # Same seed for every arm (and the A/A repeat): the comparison is paired.
    planned = plan(f"{d.seed}:{block}:{workload_name}:{rate}", rate * d.capacity_rps,
                   d.requests_per_cell, d.warmup_s, len(prefixes), workload.hot_share)
    bodies = [{"model": spec.environment.model, "max_tokens": d.output_tokens, "temperature": 0,
               "stream": True, "stream_options": {"include_usage": True}, "ignore_eos": True,
               "messages": [{"role": "system", "content": prefixes[p.prefix]},
                            {"role": "user", "content": suffix}]} for p in planned]
    rows, before, samples = asyncio.run(_load_and_sample(
        replicas, block, name,
        run_load(f"http://127.0.0.1:{args.gateway_port}", api_key, planned, bodies),
        d.warmup_s))
    after = _scrape(replicas, block, name)
    procs.remove(gateway)
    _stop([gateway])
    record = {"block": block, "cell": name, "workload": workload_name, "rate": rate,
              "arm": arm_name, "aa": aa, "target_rps": rate * d.capacity_rps,
              "reset_verified": reset_ok,
              "queries": sum(r["queries"] for r in after) - sum(r["queries"] for r in before),
              "hits": sum(r["hits"] for r in after) - sum(r["hits"] for r in before)}
    requests = [{"block": block, "cell": name, **row} for row in rows]
    return record, requests, before + samples + after


def run(spec: RoutingSpec, args: argparse.Namespace, blocks: list[int], progress) -> Path:
    started = time.time()
    env = preflight(spec, args)
    tmp = Path(tempfile.mkdtemp(prefix="bundle.tmp-", dir=args.out.resolve()))
    work = Path(tempfile.mkdtemp(prefix="lab-run-"))  # holds the gateway key; never bundled
    (work / "logs").mkdir()
    api_key = secrets.token_hex(24)
    _write_gateway_config(spec, args, work, api_key)
    for name in ("cells.jsonl", "requests.jsonl", "engine_metrics.jsonl"):
        (tmp / name).touch()
    procs: list[subprocess.Popen] = []
    launches: list[dict] = []
    resolved = None
    invalid_blocks = 0
    try:
        for block in blocks:
            progress("block_start", block=block)
            replicas = _launch_replicas(spec, args, env, block, work / "logs", procs)
            launches += replicas
            prefixes, suffix, sizes = _build_prefixes(
                spec, f"http://127.0.0.1:{args.replica_ports[0]}", replicas[0]["block_size"])
            if resolved not in (None, sizes):
                raise ValidityAbort(f"resolved workload changed between blocks: {sizes}")
            resolved = sizes
            cells = expected_cells(spec)
            random.Random(f"{spec.design.seed}:{block}").shuffle(cells)
            block_bad = False
            for cell in cells:
                record, requests, samples = run_cell(
                    spec, args, block, cell, replicas, prefixes, suffix, work, api_key, procs)
                bundle.append_jsonl(tmp / "cells.jsonl", [record])
                bundle.append_jsonl(tmp / "requests.jsonl", requests)
                bundle.append_jsonl(tmp / "engine_metrics.jsonl", samples)
                problems = cell_problems(spec, record, cell_summary(record, requests))
                block_bad |= bool(problems)
                progress("cell_done", block=block, cell=record["cell"], problems=problems)
            _stop(procs)
            if args.target != "stub":
                _wait_gpus_idle()
            invalid_blocks += block_bad
            if invalid_blocks > spec.validity.max_invalid_blocks:
                raise ValidityAbort(f"{invalid_blocks} invalid blocks exceed the spec's limit")
    finally:
        _stop(procs)
        bundle.copy_logs(work / "logs", tmp / "logs")  # kept for crashed runs too
        shutil.rmtree(work, ignore_errors=True)
    manifest = {
        "bundle_version": bundle.BUNDLE_VERSION, "runner_version": RUNNER_VERSION,
        "spec": spec.model_dump(mode="json"), "spec_hash": spec_hash(spec),
        "target": args.target, "blocks": blocks, "created": started,
        "model": spec.environment.model, "revision": spec.environment.revision,
        **{k: env[k] for k in ("git", "gpus", "driver", "foreign_processes", "tokenizer_sha256")},
        "replicas": launches, "resolved_workload": resolved,
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return bundle.finalize(tmp)


def preflight_eval(spec: EvalSpec, args: argparse.Namespace) -> dict[str, Any]:
    env: dict[str, Any] = {"git": _git(), "gpus": [], "driver": None, "foreign_processes": [],
                           "served_models": {}, "tokenizers": {}}
    if problems := eval_problems(spec):
        raise PreflightError("; ".join(problems))
    if env["git"]["dirty"] and not args.allow_dirty:
        raise PreflightError("working tree is dirty; commit or pass --allow-dirty")
    try:
        smoke._require_free(args.gateway_port)
    except AssertionError as exc:
        raise PreflightError(str(exc)) from exc
    if args.target == "stub":
        return env
    launched = [a for a in spec.arms if a.endpoint is None]
    try:
        gpus = smoke._smi("gpu=name,driver_version")
        env["gpus"] = [g.split(",")[0].strip() for g in gpus]
        env["driver"] = gpus[0].split(",")[-1].strip() if gpus else None
        if launched:
            env["foreign_processes"] = smoke._smi("compute-apps=pid,used_memory")
    except (OSError, subprocess.CalledProcessError) as exc:
        if launched:  # external endpoints may run on another host
            raise PreflightError(f"nvidia-smi failed: {exc}") from exc
    if launched:
        if not env["gpus"]:
            raise PreflightError("launching eval servers needs a GPU")
        if env["foreign_processes"]:
            raise PreflightError(f"GPUs are not idle: {env['foreign_processes']}")
        try:
            smoke._require_free(args.replica_ports[0])
        except AssertionError as exc:
            raise PreflightError(str(exc)) from exc
    for arm in spec.arms:
        if arm.endpoint is None:
            try:
                env["tokenizers"][arm.name] = _tokenizer_sha256(arm.model, arm.revision)
            except Exception as exc:  # noqa: BLE001 - without it the model is unidentified
                raise PreflightError(f"arm {arm.name}: cannot hash the tokenizer: "
                                     f"{type(exc).__name__}: {exc}") from exc
            continue
        try:
            headers = {}
            if arm.api_key_env:
                key = os.environ.get(arm.api_key_env)
                if not key:
                    raise PreflightError(f"arm {arm.name}: set {arm.api_key_env} first")
                headers["Authorization"] = f"Bearer {key}"
            res = httpx.get(f"{arm.endpoint.rstrip('/')}/models", headers=headers, timeout=30,
                            trust_env=False)
            served = res.raise_for_status().json()["data"]
            ids = [m["id"] for m in served]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise PreflightError(f"arm {arm.name}: cannot list models at {arm.endpoint}: "
                                 f"{type(exc).__name__}") from exc
        if arm.model not in ids:
            raise PreflightError(f"arm {arm.name}: {arm.endpoint} serves {ids}, not {arm.model}")
        env["served_models"][arm.name] = ids
    return env


def _eval_server_cmd(spec: EvalSpec, arm, port: int) -> list[str]:
    cmd = ["vllm", "serve", arm.model, "--revision", arm.revision, "--dtype", "float16",
           "--host", "127.0.0.1", "--port", str(port),
           "--max-model-len", str(spec.serving.max_model_len),
           "--enable-auto-tool-choice", "--tool-call-parser", spec.serving.tool_call_parser]
    if arm.quantization:
        cmd += ["--quantization", arm.quantization]
    return cmd


def _launch_eval_server(spec: EvalSpec, args: argparse.Namespace, arm, log: Path,
                        procs: list) -> dict[str, Any]:
    port = args.replica_ports[0]
    smoke._require_free(port)
    cmd = _eval_server_cmd(spec, arm, port)
    proc = smoke._spawn(cmd, {**os.environ, "CUDA_VISIBLE_DEVICES": "0"}, log)
    procs.append(proc)
    record = {"arm": arm.name, "gpu": 0, "pid": proc.pid, "args": cmd, "started": time.time(),
              "model": arm.model, "revision": arm.revision}
    url = f"http://127.0.0.1:{port}"
    smoke._wait_healthy(proc, f"{url}/health", log, args.start_timeout, poll_s=0.5)
    version = httpx.get(f"{url}/version", timeout=30, trust_env=False)
    version = version.raise_for_status().json()["version"]
    if version.split("+")[0] != spec.serving.vllm_version:
        raise PreflightError(f"vLLM {version} != {spec.serving.vllm_version}")
    return {**record, "vllm_version": version}


class _TrialLog:
    """run_eval's store: each trial is appended as it finishes, so a crash keeps the done ones."""

    def __init__(self, path: Path, arm: str, progress) -> None:
        self.path, self.arm, self.progress = path, arm, progress

    def add(self, row: dict[str, Any]) -> None:
        row = {"arm": self.arm, "task": row["task_id"], **row}
        del row["task_id"], row["eval_id"], row["passed"]
        bundle.append_jsonl(self.path, [row])
        self.progress("trial_done", arm=self.arm, task=row["task"], trial=row["trial"],
                      status=row["status"])


async def _eval_arm(spec: EvalSpec, args: argparse.Namespace, arm, key: str, db: Path,
                    store: _TrialLog) -> None:
    by_id = {t.id: t for t in TASKS}
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.gateway_port}",
                                 timeout=CLIENT_TIMEOUT, trust_env=False) as client:
        await run_eval(
            client=client, model=arm.model, api_key=key, tool=SqlTool(db), db_path=db,
            eval_id=arm.name, k=spec.k, tasks=[by_id[t] for t in spec.tasks], store=store,
            concurrency=args.concurrency, temperature=spec.temperature, seed_base=spec.seed_base if arm.send_seed else None,
            infra_retry_max=spec.infra_retry_max, grader=spec.grader_primary,
        )


def _copy_recorder(source: Path, target: Path) -> None:
    """A consistent single-file copy, including what is still only in the WAL."""
    with contextlib.closing(sqlite3.connect(source)) as src, \
            contextlib.closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")


def run_eval_experiment(spec: EvalSpec, args: argparse.Namespace, progress) -> Path:
    started = time.time()
    env = preflight_eval(spec, args)
    tmp = Path(tempfile.mkdtemp(prefix="bundle.tmp-", dir=args.out.resolve()))
    work = Path(tempfile.mkdtemp(prefix="lab-run-"))  # holds the gateway key; never bundled
    (work / "logs").mkdir()
    api_key = secrets.token_hex(24)
    for name in ("cells.jsonl", "requests.jsonl", "engine_metrics.jsonl", "eval_trials.jsonl"):
        (tmp / name).touch()
    db = dataset.build_db(work / "data.db", dataset.DEFAULT_SEED)
    procs: list[subprocess.Popen] = []
    servers: list[dict[str, Any]] = []
    try:
        for index, arm in enumerate(spec.arms):
            progress("arm_start", arm=arm.name)
            endpoint = arm.endpoint
            if args.target == "stub":
                port = args.replica_ports[0]
                smoke._require_free(port)
                log = work / "logs" / f"stub-{arm.name}.log"
                proc = smoke._spawn(
                    [sys.executable, str(ROOT / "lab/stub_worker.py"), "--port", str(port),
                     "--model", arm.model, "--ttft-ms", "0",
                     "--scripted-q", str(args.stub_q[index % len(args.stub_q)])],
                    dict(os.environ), log)
                procs.append(proc)
                smoke._wait_healthy(proc, f"http://127.0.0.1:{port}/health", log,
                                    args.start_timeout, poll_s=0.2)
                endpoint = f"http://127.0.0.1:{port}/v1"
            elif arm.endpoint is None:
                record = _launch_eval_server(spec, args, arm,
                                             work / "logs" / f"vllm-{arm.name}.log", procs)
                servers.append({**record, "tokenizer_sha256": env["tokenizers"][arm.name]})
                endpoint = f"http://127.0.0.1:{args.replica_ports[0]}/v1"
                env["served_models"][arm.name] = [arm.model]
            tenant = {"id": "lab", "api_key": api_key, "rpm_limit": 10**9,
                      "record_allowed": True, "allowed_models": [arm.model]}
            worker = {"id": "worker-a", "model": arm.model, "base_url": endpoint}
            if arm.api_key_env and args.target != "stub":
                worker["api_key_env"] = arm.api_key_env
            (work / "tenants.yaml").write_text(yaml.safe_dump({"tenants": [tenant]}),
                                               encoding="utf-8")
            (work / "workers.yaml").write_text(yaml.safe_dump({"workers": [worker]}),
                                               encoding="utf-8")
            _start_gateway(args, work, procs, "round_robin", recorder_db=work / "runs.db")
            asyncio.run(_eval_arm(spec, args, arm, api_key, db,
                                  _TrialLog(tmp / "eval_trials.jsonl", arm.name, progress)))
            _stop(procs)
            if args.target != "stub" and arm.endpoint is None:
                _wait_gpus_idle()
        _copy_recorder(work / "runs.db", tmp / "recorder.db")
    finally:
        _stop(procs)
        bundle.copy_logs(work / "logs", tmp / "logs")
        shutil.rmtree(work, ignore_errors=True)
    manifest = {
        "bundle_version": bundle.BUNDLE_VERSION, "runner_version": RUNNER_VERSION,
        "spec": spec.model_dump(mode="json"), "spec_hash": spec_hash(spec),
        "target": args.target, "blocks": [], "created": started,
        **{k: env[k] for k in ("git", "gpus", "driver", "foreign_processes")},
        "tokenizer_sha256": None, "replicas": [], "arm_servers": servers,
        "resolved_workload": {"dataset_seed": dataset.DEFAULT_SEED, "concurrency": args.concurrency,
                              "served_models": env["served_models"]},
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return bundle.finalize(tmp)


def _block_range(text: str) -> tuple[int, int]:
    low, _, high = text.partition("-")
    return int(low), int(high or low)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("run", help="run an experiment spec and write a bundle")
    cmd.add_argument("--spec", type=Path, required=True, help="JSON or YAML")
    cmd.add_argument("--out", type=Path, required=True)
    cmd.add_argument("--blocks", type=_block_range, help="a-b, zero-based and inclusive")
    cmd.add_argument("--target", choices=("local", "kaggle", "stub"), default="local")
    cmd.add_argument("--allow-dirty", action="store_true")
    cmd.add_argument("--gateway-port", type=int, default=8000)
    cmd.add_argument("--replica-ports", type=int, nargs=2, default=[8001, 8002])
    cmd.add_argument("--start-timeout", type=float, default=900.0)
    cmd.add_argument("--stub-ttft-ms", type=float, default=50.0)
    cmd.add_argument("--stub-q", type=float, nargs="+", default=[1.0],
                     help="eval stub only: success probability of the scripted model, per arm")
    cmd.add_argument("--concurrency", type=int, default=4, help="eval only: trials at once")
    args = parser.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    events = args.out / "progress.jsonl"

    def progress(event: str, **fields: Any) -> None:
        row = {"t": time.time(), "event": event, **fields}
        bundle.append_jsonl(events, [row])
        print(json.dumps(row), flush=True)

    def cancel(*_: Any) -> None:
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), cancel)
            except ValueError:  # not the main thread
                pass

    lock = hold_lock(args.out / "runner.lock")  # lets the Lab tell a live runner from a dead one
    if lock is None:
        print("another runner is using this output directory", file=sys.stderr)
        return 2
    code, fields = 1, {}
    try:
        try:
            spec = parse_spec(yaml.safe_load(args.spec.read_text(encoding="utf-8")))
        except (ValueError, OSError, yaml.YAMLError) as exc:  # ValueError covers validation
            raise PreflightError(f"cannot load spec: {exc}") from exc
        if isinstance(spec, EvalSpec):
            if args.blocks or args.concurrency < 1:
                raise PreflightError("evals take no --blocks and need --concurrency >= 1")
            final = run_eval_experiment(spec, args, progress)
        else:
            low, high = args.blocks or (0, spec.design.blocks - 1)
            if not 0 <= low <= high < spec.design.blocks:
                raise PreflightError(f"--blocks must lie in 0-{spec.design.blocks - 1}")
            final = run(spec, args, list(range(low, high + 1)), progress)
        code, fields = 0, {"bundle": final.name}
    except PreflightError as exc:
        code, fields = 2, {"error": str(exc)}
    except ValidityAbort as exc:
        code, fields = 3, {"error": str(exc)}
    except KeyboardInterrupt:
        code, fields = 130, {"error": "cancelled"}
    except Exception as exc:  # noqa: BLE001 - reported as a crash; no COMPLETE is written
        traceback.print_exc()
        code, fields = 1, {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        progress("exit", code=code, **fields)
        lock.close()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
