"""Decisions 8 and 9: infrastructure outcomes, trial isolation, resend, gate skips, graders."""

import asyncio
import json

import httpx
import pytest

import agent
from agent import run_agent
from gate import compare
from harness import KEY, MODEL, Gateway
from runner import run_eval
from scripted_model import ScriptedModel
from tasks import TASKS, grade, grade_normalized

TASK = next(t for t in TASKS if t.id == "total_orders")


class Flaky:
    """Delivers the request, then loses the response: what a client timeout looks like."""

    def __init__(self, inner, lose: int, matching: str = ""):
        self.inner, self.lose, self.matching, self.seen = inner, lose, matching, []

    async def post(self, url, *, headers=None, json=None):
        response = await self.inner.post(url, headers=headers, json=json)
        if url.endswith("completions"):
            self.seen.append((headers["x-atlas-step"], json.get("seed")))
            if self.lose and self.matching in headers["x-atlas-run-id"]:
                self.lose -= 1
                raise httpx.ReadTimeout("lost")
        return response


def test_timeout_resends_the_same_step_without_calling_the_model_twice(tmp_path):
    model = ScriptedModel(q=1.0)
    gw = Gateway(tmp_path, model)

    async def go():
        async with gw.client() as inner:
            client = Flaky(inner, lose=1)
            result = await run_agent(client, model=MODEL, question=TASK.question, tool=gw.tool,
                                     run_id="r", api_key=KEY, provider_backoff_s=0, seed=5,
                                     temperature=0.5)
            return client, result

    try:
        client, result = asyncio.run(go())
    finally:
        gw.close()
    assert result.status == "answered" and result.tags == ["client_timeout"]
    assert client.seen == [("0", 5), ("0", 5), ("1", 5)]
    assert model.calls == 2  # the resent step was served from the recording


class Rows(list):
    add = list.append


def _eval(tmp_path, *, lose=0, matching="", retries=0, tool=None):
    gw = Gateway(tmp_path, ScriptedModel(q=1.0))
    rows = Rows()

    async def go():
        async with gw.client() as inner:
            await run_eval(client=Flaky(inner, lose, matching), model=MODEL, api_key=KEY,
                           tool=tool or gw.tool, db_path=gw.db, eval_id="e", k=2, tasks=[TASK],
                           store=rows, provider_backoff_s=0, infra_retry_max=retries,
                           seed_base=10, temperature=0.5)

    try:
        asyncio.run(go())
    finally:
        gw.close()
    return {r["trial"]: r for r in rows}


def test_a_timed_out_trial_is_unscored_or_retried_with_the_same_seed(tmp_path):
    lose = agent.MAX_TRANSPORT_RETRIES + 1
    rows = _eval(tmp_path / "a", lose=lose, matching="e/total_orders/0")
    assert rows[0]["status"] == "client_timeout" and not rows[0]["scored"]
    assert rows[0]["passed_strict"] is None and rows[1]["passed_strict"] is True

    rows = _eval(tmp_path / "b", lose=lose, matching="e/total_orders/0", retries=1)
    assert rows[0]["scored"] and rows[0]["attempt"] == 1 and rows[0]["seed"] == 10
    assert rows[0]["run_id"] == "e/total_orders/0/a1"
    assert rows[0]["tags"] == ["retried:client_timeout"]


class BrokenTool:
    def run(self, sql):
        raise RuntimeError("boom")


def test_one_trial_exception_does_not_abort_the_eval(tmp_path):
    rows = _eval(tmp_path, tool=BrokenTool())
    assert [r["status"] for r in rows.values()] == ["trial_error", "trial_error"]
    assert not any(r["scored"] for r in rows.values())


def test_gate_skips_and_reports_short_tasks():
    def rows(short_status):
        return [{"task_id": t, "trial": i, "passed": True, "tags": [],
                 "status": short_status if (t, i) == ("b", 0) else "answered"}
                for t in ("a", "b") for i in range(2)]

    result = compare(rows("answered"), rows("rate_limited"), 2)
    assert result.passed and result.skipped == ("b",)
    with pytest.raises(ValueError, match="scored trials"):
        compare(rows("answered"), rows("answered"), 3)


@pytest.mark.parametrize(("expected", "answer"), [
    (42, "**ANSWER: 42**"), (42, "ANSWER: **42**"), (42, "ANSWER: 42 customers"),
    (42, "The answer is 42."), (1234.5, "ANSWER: 1234.5 USD"), ("north", "ANSWER: North region"),
    ("north", "ANSWER: 'north'"), ("north", "ANSWER: **North**"),
])
def test_normalized_grader_forgives_presentation(expected, answer):
    assert grade_normalized(expected, answer) and not grade(expected, answer)


@pytest.mark.parametrize(("expected", "answer"), [
    (42, "ANSWER: 43 customers"), (42, "ANSWER: not 42"), (42, "ANSWER: 42 or 43"),
    (42, "ANSWER: 42 thousand"), (42, "ANSWER: 42k"), ("north", "ANSWER: north or south"),
    ("north", "I think it is north"), (42, ""), (42, None), (42, "ANSWER: **"),
])
def test_normalized_grader_still_rejects_wrong_answers(expected, answer):
    assert not grade_normalized(expected, answer)


def test_spike_compares_replies_not_request_hashes():
    from spike import _reply_text

    def body(call_id, text):
        return json.dumps({"id": call_id, "choices": [{"message": {"content": text}}]}).encode()

    assert _reply_text(body("1", "a")) == _reply_text(body("2", "a"))
    assert _reply_text(body("1", "a")) != _reply_text(body("1", "b"))
