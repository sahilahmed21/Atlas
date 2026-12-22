"""Provider spike: does a real OpenAI-compatible provider work through the gateway?

    GEMINI_API_KEY=... python evals/spike.py [model] [tasks] [trials]

Checks: upstream auth via the gateway's api_key_env, tool-call round trip, whether repeated
runs differ, and what the provider's rate limits do. Strictly sequential. The request cap is hard:
the request that would exceed it is never sent, and the completed runs are still written, with a
`stopped_early` block naming the unfinished run. The key is read from the environment by the
gateway and is never printed or stored.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("platform/gateway", "platform/tenant", "platform/registry", "platform/router",
            "platform/observability", "platform/recorder", "workers", "evals"):
    sys.path.insert(0, str(ROOT / sub))

import httpx  # noqa: E402

from agent import run_agent  # noqa: E402
from app import create_app  # noqa: E402
from dataset import DEFAULT_SEED, build_db  # noqa: E402
from pacing import Pacer  # noqa: E402
from recorder import Recorder  # noqa: E402
from report import UNSCORED, summarize  # noqa: E402
from sql_tool import SqlTool  # noqa: E402
from tasks import TASKS, grade, ground_truth  # noqa: E402

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
KEY_ENV = "GEMINI_API_KEY"
TENANT, GW_KEY = "evals", "sk-spike"
MAX_REQUESTS = 40  # hard stop for the whole spike, checked before every request
RPM = 5  # provider limit being paced against (free tier)


class RequestCapReached(Exception):
    """The next request would exceed the spike's request budget; it was not sent."""


class CappedClient:
    """Wraps the gateway client and refuses the request that would exceed `limit`.

    Counts gateway requests, an upper bound on provider calls (a throttled or replayed request
    never reaches the provider), so the provider bill can never exceed the cap.
    """

    def __init__(self, client: httpx.AsyncClient, limit: int) -> None:
        self._client, self.limit, self.sent = client, limit, 0

    async def post(self, *args, **kwargs) -> httpx.Response:
        if self.sent >= self.limit:
            raise RequestCapReached(f"request cap {self.limit} reached")
        self.sent += 1
        return await self._client.post(*args, **kwargs)


def _reply_text(resp_body: bytes) -> list:
    """The model's text and tool calls, without ids or timestamps."""
    try:
        message = json.loads(resp_body)["choices"][0]["message"]
        return [message.get("content")] + [
            [c["function"]["name"], c["function"]["arguments"]]
            for c in message.get("tool_calls") or []]
    except (ValueError, KeyError, IndexError, TypeError):
        return [resp_body.decode("utf-8", "replace")]


async def main(
    model: str,
    n_tasks: int,
    trials: int,
    *,
    max_requests: int = MAX_REQUESTS,
    rpm: float | None = RPM,
    worker_client_factory=None,
) -> dict:
    """Run the spike. Tripping the request cap stops early but still returns every completed run."""
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        (wd / "t.yaml").write_text(
            f"tenants:\n  - id: {TENANT}\n    api_key: {GW_KEY}\n    rpm_limit: 1000000\n"
            f"    record_allowed: true\n    allowed_models: [{model}]\n", encoding="utf-8")
        (wd / "w.yaml").write_text(
            f"workers:\n  - id: provider\n    model: {model}\n    base_url: {BASE_URL}\n"
            f"    api_key_env: {KEY_ENV}\n", encoding="utf-8")
        db = build_db(wd / "data.db", DEFAULT_SEED)
        tool, truth = SqlTool(db), ground_truth(db)
        rec = Recorder(wd / "runs.db")
        app = create_app(tenants_path=wd / "t.yaml", workers_path=wd / "w.yaml", recorder=rec,
                         worker_client_factory=worker_client_factory)
        runs = []
        stopped_early = None
        pacer = Pacer(rpm=rpm) if rpm else None
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gw", timeout=120) as http:
                client = CappedClient(http, max_requests)
                for task, trial in ((t, i) for t in TASKS[:n_tasks] for i in range(trials)):
                    run_id = f"spike/{task.id}/{trial}"
                    t0 = time.perf_counter()
                    try:
                        res = await run_agent(client, model=model, question=task.question,
                                              tool=tool, run_id=run_id, api_key=GW_KEY,
                                              pacer=pacer, provider_backoff_s=15)
                    except RequestCapReached:
                        stopped_early = {"reason": "request_cap", "cap": max_requests,
                                         "requests_sent": client.sent,
                                         "unfinished_run": run_id}
                        break
                    wall = time.perf_counter() - t0
                    run = await rec.get_run(TENANT, run_id)
                    steps = run["steps"]
                    errors = []
                    for s in steps:
                        if s["outcome"] != "ok":
                            full = await rec.get_step(TENANT, run_id, s["step"])
                            errors.append(json.loads(full.resp_body)["error"]["message"])
                    replies = []
                    for s in steps:
                        if s["outcome"] == "ok":
                            full = await rec.get_step(TENANT, run_id, s["step"])
                            replies.append(_reply_text(full.resp_body))
                    runs.append({
                        "errors": errors, "replies": replies,
                        "task": task.id, "trial": trial, "status": res.status,
                        "passed": res.status == "answered" and grade(truth[task.id], res.final_text),
                        "tags": res.tags, "requests": res.requests, "tool_calls": res.tool_calls,
                        "wall_s": round(wall, 2),
                        "req_hashes": [s["req_hash"] for s in steps],
                        "outcomes": [s["outcome"] for s in steps],
                        "prompt_tokens": sum(s["prompt_tokens"] or 0 for s in steps),
                        "completion_tokens": sum(s["completion_tokens"] or 0 for s in steps),
                        "completion_ms": [round(s["completion_ms"] or 0) for s in steps],
                    })
        finally:
            rec.close()
    by_task: dict[str, list] = {}
    for r in runs:
        if r["status"] not in UNSCORED:  # an infrastructure failure is not a different answer
            by_task.setdefault(r["task"], []).append(json.dumps(r["replies"]))
    scored = [
        {"task_id": r["task"], "passed": r["passed"], "status": r["status"], "tags": r["tags"]}
        for r in runs
    ]
    try:
        reliability = summarize(scored, k=trials)
    except ValueError as exc:
        reliability = {"error": str(exc)}
    step_ms = sorted(m for r in runs for m in r["completion_ms"])
    wall_s = sorted(r["wall_s"] for r in runs)

    def pct(values: list[float], q: float) -> float | None:
        return round(values[min(len(values) - 1, int(q * len(values)))], 1) if values else None

    prompt_tokens = sum(r["prompt_tokens"] for r in runs)
    completion_tokens = sum(r["completion_tokens"] for r in runs)
    result = {
        "model": model, "runs": runs,
        "tasks": len({r["task"] for r in runs}), "trials": trials,
        "requests": sum(r["requests"] for r in runs),
        "errors": sum(o != "ok" for r in runs for o in r["outcomes"]),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "latency_ms": {"step_p50": pct(step_ms, 0.50), "step_p95": pct(step_ms, 0.95),
                       "wall_p50": pct(wall_s, 0.50), "wall_p95": pct(wall_s, 0.95)},
        "reliability": reliability,
        # Compares what the model said: request hashes differ per trial by construction.
        "repeat_runs_differ": {t: len(set(r)) > 1 for t, r in by_task.items() if len(r) > 1},
    }
    if stopped_early is not None:
        result["stopped_early"] = stopped_early
    price_in = float(os.environ.get("PRICE_IN_PER_MTOK", "0") or 0)
    price_out = float(os.environ.get("PRICE_OUT_PER_MTOK", "0") or 0)
    if price_in or price_out:
        result["pricing"] = {
            "in_per_mtok": price_in, "out_per_mtok": price_out,
            "cost_usd": round(prompt_tokens * price_in / 1e6
                              + completion_tokens * price_out / 1e6, 6),
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", default="gemini-3.8-flash")
    parser.add_argument("tasks", type=int, nargs="?", default=3)
    parser.add_argument("trials", type=int, nargs="?", default=2)
    args = parser.parse_args()
    if not os.environ.get(KEY_ENV):
        raise SystemExit(f"set {KEY_ENV} first")
    out = asyncio.run(main(args.model, args.tasks, args.trials))
    dest = ROOT / "results" / "real"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "spike.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "runs"}, indent=2))
    for r in out["runs"]:
        print(r["task"], r["trial"], r["status"], "pass" if r["passed"] else "FAIL", r["tags"],
              "req", r["requests"], "tok", r["prompt_tokens"], r["completion_tokens"],
              "ms", r["completion_ms"], r["outcomes"], r["errors"])
