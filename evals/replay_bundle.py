"""Replay every recorded step of a Lab bundle with the model blocked; compare bytes.

    python evals/replay_bundle.py results/real-pilot/bundle/recorder.db
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in (
    "platform/gateway", "platform/tenant", "platform/router", "platform/registry",
    "platform/observability", "platform/recorder", "workers")]

import httpx  # noqa: E402


class NoModel:
    def __init__(self) -> None:
        self.calls = 0

    async def chat_completions(self, payload, stats):
        self.calls += 1
        raise AssertionError("replay reached the model")

    async def stream_chat_completions(self, payload, stats):
        self.calls += 1
        raise AssertionError("replay reached the model")
        yield  # pragma: no cover


async def _replay(source: Path, work: Path) -> dict:
    from app import create_app
    from recorder import Recorder

    shutil.copy(source, work / "runs.db")  # never write to the committed evidence
    con = sqlite3.connect(work / "runs.db")
    rows = con.execute(
        "SELECT tenant_id, run_id, step, req_body, resp_status, resp_body FROM steps "
        "ORDER BY tenant_id, run_id, step").fetchall()
    con.close()
    tenants = sorted({r[0] for r in rows})
    models = sorted({json.loads(r[3])["model"] for r in rows})
    (work / "t.yaml").write_text(json.dumps({"tenants": [
        {"id": t, "api_key": f"sk-replay-{t}", "rpm_limit": 1_000_000,
         "record_allowed": True, "allowed_models": models} for t in tenants]}), encoding="utf-8")
    (work / "w.yaml").write_text(json.dumps({"workers": [
        {"id": f"w{i}", "model": m, "base_url": "http://none/v1"}
        for i, m in enumerate(models)]}), encoding="utf-8")

    model = NoModel()
    recorder = Recorder(work / "runs.db")
    app = create_app(tenants_path=work / "t.yaml", workers_path=work / "w.yaml",
                     worker_client_factory=lambda _url: model, recorder=recorder)
    identical = 0
    statuses: Counter[int] = Counter()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://gw") as http:
            for tenant, run, step, request, status, body in rows:
                r = await http.post("/v1/chat/completions", content=request, headers={
                    "authorization": f"Bearer sk-replay-{tenant}",
                    "content-type": "application/json", "x-atlas-mode": "replay",
                    "x-atlas-run-id": run, "x-atlas-step": str(step)})
                identical += (r.status_code == status and r.content == bytes(body)
                              and r.headers.get("x-atlas-replay") == "1")
                statuses[status] += 1
    finally:
        recorder.close()
    return {"models": models, "runs": len({(r[0], r[1]) for r in rows}), "steps": len(rows),
            "identical": identical, "recorded_status": dict(sorted(statuses.items())),
            "model_calls": model.calls}


def replay(source: Path) -> dict:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        return asyncio.run(_replay(source, Path(work)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Replay a bundle's recorder.db with no model.")
    parser.add_argument("recorder_db", type=Path)
    report = replay(parser.parse_args().recorder_db)
    print(json.dumps(report, indent=2))
    sys.exit(report["identical"] != report["steps"] or report["model_calls"] != 0)
