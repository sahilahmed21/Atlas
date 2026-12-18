"""A run that was refused by the gateway mid-recording (throttle, recorder busy) must still replay.

Contract: a gateway response carrying Retry-After was not recorded, so the agent retries it at the
same step. Without that, the recorded run has a hole and replay fails at the hole.
"""

import asyncio

from agent import run_agent
from harness import KEY, MODEL, TENANT, Gateway
from recorder import Recorder
from scripted_model import ScriptedModel
from tasks import TASKS


class NoModel:
    calls = 0

    async def chat_completions(self, payload, stats):
        NoModel.calls += 1
        raise AssertionError("replay reached the model")


def _record_then_replay(gw: Gateway, workdir) -> tuple:
    task = TASKS[0]
    replay_gw = Gateway(workdir / "replay", NoModel(), recorder=gw.recorder)
    NoModel.calls = 0

    async def go():
        async with gw.client() as c:
            rec = await run_agent(c, model=MODEL, question=task.question, tool=gw.tool,
                                  run_id="r1", api_key=KEY, mode="record")
        run = await gw.recorder.get_run(TENANT, "r1")
        async with replay_gw.client() as c:
            rep = await run_agent(c, model=MODEL, question=task.question, tool=gw.tool,
                                  run_id="r1", api_key=KEY, mode="replay")
        return rec, rep, [s["step"] for s in run["steps"]]

    try:
        return asyncio.run(go())
    finally:
        gw.close()


def test_run_throttled_during_recording_replays_identically(tmp_path, monkeypatch):
    import app as app_mod
    from rpm import ProcessLocalRPMLimiter

    class ThrottleSecondRequest(ProcessLocalRPMLimiter):
        seen = 0

        def try_acquire(self, tenant_id, limit):
            ThrottleSecondRequest.seen += 1
            return ThrottleSecondRequest.seen != 2 and super().try_acquire(tenant_id, limit)

    monkeypatch.setattr(app_mod, "ProcessLocalRPMLimiter", ThrottleSecondRequest)
    rec, rep, steps = _record_then_replay(Gateway(tmp_path, ScriptedModel(q=1.0)), tmp_path)

    assert rec.status == "answered" and "rate_limited" in rec.tags and rec.requests == 3
    assert steps == [0, 1]  # no hole where the throttled request was
    assert (rep.status, rep.final_text) == (rec.status, rec.final_text)
    assert NoModel.calls == 0


def test_run_hit_by_a_recorder_failure_replays_identically(tmp_path):
    class FailFirstCommit(Recorder):
        failed = False

        async def commit_step(self, step):
            if not FailFirstCommit.failed:
                FailFirstCommit.failed = True
                raise OSError("disk hiccup")
            return await super().commit_step(step)

    gw = Gateway(tmp_path, ScriptedModel(q=1.0), recorder=FailFirstCommit(tmp_path / "runs.db"))
    rec, rep, steps = _record_then_replay(gw, tmp_path)

    assert rec.status == "answered" and "gateway_unavailable" in rec.tags
    assert steps == [0, 1]
    assert (rep.status, rep.final_text) == (rec.status, rec.final_text)
    assert NoModel.calls == 0
