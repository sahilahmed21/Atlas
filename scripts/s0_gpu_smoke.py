#!/usr/bin/env python3
"""Lab S0 GPU smoke: two vLLM replicas (one per GPU) plus the gateway, PASS/FAIL/NOT RUN per item.

Run on a fresh Linux host with two idle GPUs (Kaggle T4 x2). Writes a JSON report; server logs go
next to it. Exit 0 only when every check is PASS.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx

ROOT = Path(__file__).resolve().parents[1]
MODEL = "Qwen/Qwen2.5-0.5B-Instruct"
REVISION = "7ae557604adf67be50417f59c2c2f167def9a775"  # configs/models/phase3.yaml
VLLM_VERSION = "0.26.0"  # fundamentals/experiments/vllm_load.py
KV_BLOCKS = 1000
PORTS = (8001, 8002)  # configs/models/workers.yaml
GATEWAY_PORT = 8000
API_KEY = "sk-atlas-demo-key"  # synthetic key from configs/tenants/example.yaml
IGNORE_EOS_TOKENS = 48

CHECKS = [
    f"{name}[gpu{i}]"
    for i in (0, 1)
    for name in ("serves_vllm", "block_override", "hit_counter_matches_probe", "reset_zeroes_reuse")
] + ["ignore_eos_through_gateway"]


class Report:
    def __init__(self) -> None:
        self.checks = {name: {"status": "NOT RUN", "detail": ""} for name in CHECKS}
        self.environment: dict[str, Any] = {}

    def check(self, name: str, fn: Callable[[], str]) -> bool:
        try:
            status, detail = "PASS", fn()
        except Exception as exc:  # noqa: BLE001 - every failure belongs in the report
            status, detail = "FAIL", f"{type(exc).__name__}: {exc}"
        self.checks[name] = {"status": status, "detail": detail}
        print(f"{status:7} {name}: {detail}", flush=True)
        return status == "PASS"

    @property
    def passed(self) -> bool:
        return all(c["status"] == "PASS" for c in self.checks.values())


def require(ok: bool, message: str) -> None:
    if not ok:
        raise AssertionError(message)


def counter(metrics: str, name: str) -> float:
    """Sum of a counter's samples; prometheus_client exposes counters with a _total suffix."""
    values = re.findall(rf"^{re.escape(name)}(?:_total)?(?:\{{.*\}})? +(\S+)", metrics, re.M)
    require(bool(values), f"metric {name} not found in /metrics")
    return sum(float(v) for v in values)


def _cache_counters(http: httpx.Client) -> tuple[float, float]:
    text = http.get("/metrics").raise_for_status().text
    return counter(text, "vllm:prefix_cache_queries"), counter(text, "vllm:prefix_cache_hits")


def probe(
    http: httpx.Client, prompt: str, wait_s: float = 10.0, model: str = MODEL
) -> dict[str, float]:
    """One request; returns the engine counter deltas next to the response's own usage."""
    queries, hits = _cache_counters(http)
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 1, "temperature": 0}
    usage = http.post("/v1/chat/completions", json=body).raise_for_status().json()["usage"]
    deadline = time.monotonic() + wait_s
    while True:
        queries_now, hits_now = _cache_counters(http)
        if queries_now > queries:
            break
        require(time.monotonic() < deadline, "prefix_cache_queries did not move after a request")
        time.sleep(0.2)
    return {
        "prompt_tokens": usage["prompt_tokens"],
        "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
        "queries": queries_now - queries,
        "hits": hits_now - hits,
    }


def check_block_override(http: httpx.Client, blocks: int) -> str:
    text = http.get("/metrics").raise_for_status().text
    lines = [ln for ln in text.splitlines() if ln.startswith("vllm:cache_config_info")]
    require(bool(lines), "vllm:cache_config_info not found in /metrics")
    require(
        any(f'num_gpu_blocks_override="{blocks}"' in ln for ln in lines),
        f"override {blocks} not in {lines}",
    )
    return lines[0]


def check_hit_counter(http: httpx.Client, prompt: str) -> str:
    cold, warm = probe(http, prompt), probe(http, prompt)
    require(cold["hits"] == 0, f"new prompt already had hits: {cold}")
    require(warm["queries"] == warm["prompt_tokens"], f"queries delta != prompt tokens: {warm}")
    require(warm["hits"] > 0, f"repeat request hit nothing: {warm}")
    require(warm["hits"] == warm["cached_tokens"], f"hits delta != cached_tokens: {warm}")
    return f"cold={cold} warm={warm}"


def check_reset(http: httpx.Client, prompt: str, model: str = MODEL) -> str:
    warm = probe(http, prompt, model=model)
    require(warm["hits"] > 0, f"prompt is not cached before reset: {warm}")
    res = http.post("/reset_prefix_cache").raise_for_status()
    if res.content:
        require(res.json().get("success", True) is True, f"reset refused: {res.text}")
    after = probe(http, prompt, model=model)
    require(after["hits"] == 0 and after["cached_tokens"] == 0, f"reuse after reset: {after}")
    return f"before={warm['hits']:.0f} hit tokens, after=0"


def check_ignore_eos(gateway: httpx.Client) -> str:
    body = {"model": MODEL, "max_tokens": IGNORE_EOS_TOKENS, "temperature": 0,
            "messages": [{"role": "user", "content": "Reply with only the word OK."}]}

    def tokens(extra: dict[str, Any]) -> int:
        res = gateway.post("/v1/chat/completions", json={**body, **extra}).raise_for_status()
        return res.json()["usage"]["completion_tokens"]

    control, forced = tokens({}), tokens({"ignore_eos": True})
    require(control < IGNORE_EOS_TOKENS, f"control also ran to {control} tokens; proves nothing")
    require(forced == IGNORE_EOS_TOKENS, f"ignore_eos gave {forced}, want {IGNORE_EOS_TOKENS}")
    return f"control={control} tokens, ignore_eos={forced}"


def _smi(query: str) -> list[str]:
    out = subprocess.run(
        ["nvidia-smi", f"--query-{query}", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, check=True,
    ).stdout
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def _require_free(port: int) -> None:
    with socket.socket() as s:
        require(s.connect_ex(("127.0.0.1", port)) != 0, f"port {port} is already in use")


def _wait_healthy(
    proc: subprocess.Popen, url: str, log: Path, timeout_s: float, poll_s: float = 2.0
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        require(proc.poll() is None, f"server exited with {proc.returncode}; see {log}")
        try:
            if httpx.get(url, timeout=5).status_code == 200:
                return
        except httpx.TransportError:
            pass  # not listening yet
        time.sleep(poll_s)
    raise TimeoutError(f"{url} not healthy after {timeout_s:.0f}s; see {log}")


def _spawn(cmd: list[str], env: dict[str, str], log: Path) -> subprocess.Popen:
    with log.open("w", encoding="utf-8") as sink:
        return subprocess.Popen(cmd, env=env, stdout=sink, stderr=subprocess.STDOUT)


def run(report: Report, log_dir: Path, start_timeout_s: float, procs: list) -> None:
    gpus = _smi("gpu=index,name,driver_version,memory.used")
    busy = _smi("compute-apps=pid,used_memory")
    report.environment.update(gpus=gpus, foreign_processes=busy, model=MODEL, revision=REVISION,
                              kv_blocks_override=KV_BLOCKS, launches=[])
    require(len(gpus) >= 2, f"need 2 GPUs, found {gpus}")
    require(not busy, f"GPUs are not idle: {busy}")

    served = 0
    for i, port in enumerate(PORTS):
        log = log_dir / f"vllm_gpu{i}.log"
        url = f"http://127.0.0.1:{port}"
        cmd = ["vllm", "serve", MODEL, "--revision", REVISION, "--dtype", "float16",
               "--host", "127.0.0.1", "--port", str(port), "--max-model-len", "4096",
               "--num-gpu-blocks-override", str(KV_BLOCKS), "--enable-prefix-caching",
               "--enable-prompt-tokens-details"]
        # Dev mode exposes unsafe routes; these servers only bind loopback.
        env = {**os.environ, "CUDA_VISIBLE_DEVICES": str(i), "VLLM_SERVER_DEV_MODE": "1"}

        def serves() -> str:
            _require_free(port)
            proc = _spawn(cmd, env, log)
            procs.append(proc)
            report.environment["launches"].append({"gpu": i, "pid": proc.pid, "args": cmd})
            _wait_healthy(proc, f"{url}/health", log, start_timeout_s)
            version = httpx.get(f"{url}/version", timeout=30).raise_for_status().json()["version"]
            require(version.split("+")[0] == VLLM_VERSION, f"vLLM {version} != {VLLM_VERSION}")
            used = int(_smi("gpu=memory.used")[i])
            require(used > 500, f"GPU {i} holds only {used} MiB; server is not on it")
            return f"vLLM {version}, pid {proc.pid}, {used} MiB on GPU {i}"

        if not report.check(f"serves_vllm[gpu{i}]", serves):
            continue
        served += 1
        with httpx.Client(base_url=url, timeout=120) as http:
            prompt = f"probe {uuid.uuid4().hex} " + "alpha beta gamma delta " * 100
            report.check(f"block_override[gpu{i}]", lambda: check_block_override(http, KV_BLOCKS))
            report.check(f"hit_counter_matches_probe[gpu{i}]",
                         lambda: check_hit_counter(http, prompt))
            report.check(f"reset_zeroes_reuse[gpu{i}]", lambda: check_reset(http, prompt))

    if served < len(PORTS):
        return  # the gateway check stays NOT RUN

    def through_gateway() -> str:
        _require_free(GATEWAY_PORT)
        log = log_dir / "gateway.log"
        dirs = ("platform/gateway", "platform/tenant", "platform/registry", "platform/router",
                "platform/observability", "platform/recorder", "workers")
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(str(ROOT / d) for d in dirs),
               "ATLAS_WORKERS": str(ROOT / "configs/models/workers.yaml"),
               "ATLAS_TENANTS": str(ROOT / "configs/tenants/example.yaml")}
        env.pop("ATLAS_RECORDER_DB", None)
        proc = _spawn([sys.executable, "-m", "uvicorn", "app:create_app_from_env", "--factory",
                       "--host", "127.0.0.1", "--port", str(GATEWAY_PORT)], env, log)
        procs.append(proc)
        url = f"http://127.0.0.1:{GATEWAY_PORT}"
        _wait_healthy(proc, f"{url}/healthz", log, 60)
        with httpx.Client(base_url=url, timeout=120,
                          headers={"Authorization": f"Bearer {API_KEY}"}) as gateway:
            return check_ignore_eos(gateway)

    report.check("ignore_eos_through_gateway", through_gateway)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("s0_report.json"))
    parser.add_argument("--start-timeout", type=float, default=900.0,
                        help="seconds per vLLM server, including model download")
    args = parser.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    log_dir = Path(tempfile.mkdtemp(prefix="s0-logs-", dir=args.out.resolve().parent))
    report = Report()
    report.environment["log_dir"] = str(log_dir)
    procs: list[subprocess.Popen] = []
    try:
        run(report, log_dir, args.start_timeout, procs)
    except Exception as exc:  # noqa: BLE001 - preflight failure: remaining checks stay NOT RUN
        report.environment["preflight_error"] = f"{type(exc).__name__}: {exc}"
        print(report.environment["preflight_error"], file=sys.stderr)
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        args.out.write_text(
            json.dumps({"passed": report.passed, "checks": report.checks,
                        "environment": report.environment}, indent=2),
            encoding="utf-8",
        )
    for name, result in report.checks.items():
        if result["status"] == "NOT RUN":
            print(f"NOT RUN {name}")
    print(f"S0 {'PASS' if report.passed else 'FAIL'}; report: {args.out}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
