"""Repro: a gateway RPM throttle during a recorded run leaves a step gap that breaks replay.

Run from repo root:  python <this file> C:/projects/Atlas
"""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(sys.argv[1])
for sub in ("platform/gateway", "platform/tenant", "platform/registry", "platform/router",
            "platform/observability", "platform/recorder", "workers", "evals"):
    sys.path.insert(0, str(ROOT / sub))

import app as app_mod  # noqa: E402
from rpm import ProcessLocalRPMLimiter  # noqa: E402


class DenySecondCall(ProcessLocalRPMLimiter):
    """Real limiter, except the 2nd acquire is refused once (a transient throttle)."""
    n = 0

    def try_acquire(self, tenant_id, limit):
        DenySecondCall.n += 1
        if DenySecondCall.n == 2:
            return False
        return super().try_acquire(tenant_id, limit)

    def retry_after(self, tenant_id, limit):
        return 0.01


app_mod.ProcessLocalRPMLimiter = DenySecondCall

from agent import run_agent  # noqa: E402
from harness import KEY, MODEL, TENANT, Gateway  # noqa: E402
from scripted_model import ScriptedModel  # noqa: E402
from tasks import TASKS  # noqa: E402


async def main(wd: Path) -> dict:
    gw = Gateway(wd, ScriptedModel(q=1.0))
    task = TASKS[0]
    try:
        async with gw.client() as c:
            rec = await run_agent(c, model=MODEL, question=task.question, tool=gw.tool,
                                  run_id="r1", api_key=KEY, mode="record")
            await c.post("/atlas/runs/r1/end", headers={"Authorization": f"Bearer {KEY}"})
            run = await gw.recorder.get_run(TENANT, "r1")
            rep = await run_agent(c, model=MODEL, question=task.question, tool=gw.tool,
                                  run_id="r1", api_key=KEY, mode="replay")
        return {
            "record": {"status": rec.status, "requests": rec.requests, "tags": rec.tags},
            "recorded_steps": [s["step"] for s in run["steps"]],
            "replay": {"status": rep.status, "requests": rep.requests, "tags": rep.tags},
        }
    finally:
        gw.close()


with tempfile.TemporaryDirectory() as tmp:
    print(json.dumps(asyncio.run(main(Path(tmp))), indent=2))
