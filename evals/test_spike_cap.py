"""The spike's request cap is a hard budget: never exceeded, and tripping it keeps the results."""

import asyncio

import pytest

import spike
from scripted_model import ScriptedModel


class _Counting(ScriptedModel):
    """Counts upstream (provider) calls; the cap must bound these."""


def _run(monkeypatch, *, max_requests: int, n_tasks: int = 3, trials: int = 2):
    monkeypatch.setenv(spike.KEY_ENV, "test-key-not-real")
    model = _Counting(q=1.0)
    out = asyncio.run(spike.main("scripted-model", n_tasks, trials, max_requests=max_requests,
                                 rpm=None, worker_client_factory=lambda _u: model))
    return out, model


def test_cap_trips_mid_run_and_keeps_completed_runs(monkeypatch):
    # every scripted trial takes 2 requests (tool call, answer); a cap of 5 trips inside trial 3
    out, model = _run(monkeypatch, max_requests=5)

    # trials 1-2 use requests 1-4; request 5 starts trial 3; request 6 is refused unsent
    assert model.calls == 5
    assert out["stopped_early"] == {"reason": "request_cap", "cap": 5, "requests_sent": 5,
                                    "unfinished_run": "spike/customers_in_south/0"}
    assert len(out["runs"]) == 2 and all(r["passed"] for r in out["runs"])
    assert out["requests"] == 4  # completed runs only; the unfinished run is not scored


def test_no_cap_hit_means_no_stopped_early(monkeypatch):
    out, model = _run(monkeypatch, max_requests=100, n_tasks=1, trials=2)

    assert "stopped_early" not in out
    assert len(out["runs"]) == 2 and model.calls == 4


def test_capped_client_refuses_before_sending():
    class Fake:
        sent = 0

        async def post(self, *_a, **_k):
            Fake.sent += 1

    client = spike.CappedClient(Fake(), limit=2)

    async def go():
        await client.post("/x")
        await client.post("/x")
        with pytest.raises(spike.RequestCapReached):
            await client.post("/x")

    asyncio.run(go())
    assert Fake.sent == 2 and client.sent == 2
