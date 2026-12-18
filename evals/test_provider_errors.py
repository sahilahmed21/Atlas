"""Real provider errors (429/503 from the upstream) are retried, tagged and reported apart from
injected faults and agent failures. Pacing keeps a rate-limited provider under its RPM."""

import asyncio
import time

import httpx

from harness import KEY, MODEL, Gateway


class Flaky:
    """Wraps a model; the first `failures` calls fail like a rate-limited provider."""

    def __init__(self, inner, failures, status=429):
        self.inner, self.failures, self.status, self.calls = inner, failures, status, 0

    async def chat_completions(self, payload, stats):
        self.calls += 1
        if self.calls <= self.failures:
            raise httpx.HTTPStatusError(
                "provider", request=httpx.Request("POST", "http://p"),
                response=httpx.Response(self.status))
        return await self.inner.chat_completions(payload, stats)

    async def stream_chat_completions(self, payload, stats):
        raise AssertionError("not used")
        yield  # pragma: no cover


class Forbidden:
    async def chat_completions(self, payload, stats):
        raise AssertionError("replay must not reach the upstream")

    async def stream_chat_completions(self, payload, stats):
        raise AssertionError("replay must not reach the upstream")
        yield  # pragma: no cover


def _agent(gw, client, run_id, **kw):
    from agent import run_agent
    from tasks import TASKS

    task = next(t for t in TASKS if t.id == "total_orders")
    return run_agent(client, model=MODEL, question=task.question, tool=gw.tool, run_id=run_id,
                     api_key=KEY, provider_backoff_s=0, **kw)


def test_real_provider_429_is_retried_tagged_and_not_counted_as_an_agent_step(tmp_path):
    from scripted_model import ScriptedModel

    gw = Gateway(tmp_path, Flaky(ScriptedModel(q=1.0), failures=2))

    async def go():
        async with gw.client() as c:
            return await _agent(gw, c, "p1", max_steps=3)

    try:
        result = asyncio.run(go())
    finally:
        gw.close()

    assert result.status == "answered" and "provider_429" in result.tags
    assert "http_error" not in result.tags
    assert result.requests == 4  # 2 rate-limited attempts + the 2 real turns (3 allowed)


def test_persistent_provider_errors_end_as_provider_error_not_http_error(tmp_path):
    from scripted_model import ScriptedModel

    gw = Gateway(tmp_path, Flaky(ScriptedModel(q=1.0), failures=99, status=503))

    async def go():
        async with gw.client() as c:
            return await _agent(gw, c, "p2")

    try:
        result = asyncio.run(go())
    finally:
        gw.close()

    assert result.status == "provider_error" and "provider_503" in result.tags
    assert "http_error" not in result.tags


def test_replay_reproduces_a_run_that_survived_provider_errors(tmp_path):
    from scripted_model import ScriptedModel

    gw = Gateway(tmp_path, Flaky(ScriptedModel(q=1.0), failures=2))

    async def record():
        async with gw.client() as c:
            return await _agent(gw, c, "p3", max_steps=3)

    async def replay(gw2):
        async with gw2.client() as c:
            return await _agent(gw2, c, "p3", max_steps=3, mode="replay")

    try:
        first = asyncio.run(record())
        gw2 = Gateway(tmp_path / "replay", Forbidden(), recorder=gw.recorder)
        second = asyncio.run(replay(gw2))
    finally:
        gw.close()

    assert second.status == first.status == "answered"
    assert second.final_text == first.final_text and second.tags == first.tags


def test_report_separates_provider_error_runs_from_agent_results():
    from report import summarize

    def row(task, trial, passed, status="answered", tags=()):
        return {"task_id": task, "trial": trial, "passed": passed, "status": status,
                "tags": list(tags), "run_id": f"{task}/{trial}"}

    rows = [row("a", i, True) for i in range(3)] + [row("b", i, i == 0) for i in range(3)]
    rows[1] = row("a", 1, False, "provider_error", ["provider_429", "provider_error"])
    rows[3] = row("b", 0, True, tags=["provider_429"])  # survived a retry: still a valid trial
    out = summarize(rows, k=2)

    assert out["provider_errors"]["runs"] == 1
    assert out["provider_errors"]["by_tag"] == {"provider_429": 2, "provider_error": 1}
    assert out["trials_scored"] == 5  # the provider_error run is not scored


def test_pacer_spaces_calls_to_the_requested_rate():
    from pacing import Pacer

    pacer = Pacer(rpm=1200)  # one call per 0.05 s

    async def go():
        t0 = time.perf_counter()
        for _ in range(4):
            await pacer()
        return time.perf_counter() - t0

    assert asyncio.run(go()) >= 0.14
