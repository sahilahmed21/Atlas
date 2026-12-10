"""Regression tests for agent-level tool discipline, throttling, and client timeouts."""

import asyncio
import json

import httpx

from agent import run_agent
from dataset import DEFAULT_SEED, build_db
from harness import CLIENT_TIMEOUT, Gateway
from sql_tool import SqlTool
from tasks import TASKS


class QueueClient:
    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.calls = 0

    async def post(self, _url: str, **_kwargs) -> httpx.Response:
        self.calls += 1
        return self.responses.pop(0)


def _tool_response(sql: str) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "run_sql", "arguments": json.dumps({"sql": sql})},
                }],
            },
        }],
    })


def _answer_response(text: str = "ANSWER: 42") -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": text}}],
    })


def _rate_limit_response(retry_after: str | None) -> httpx.Response:
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    return httpx.Response(
        429,
        headers=headers,
        json={"error": {"message": "Rate limit exceeded", "type": "rate_limit_error"}},
    )


def _run(client: QueueClient, tmp_path, *, run_id: str, **kwargs):
    task = TASKS[0]
    tool = SqlTool(build_db(tmp_path / "data.db", DEFAULT_SEED))
    return asyncio.run(run_agent(
        client, model="fake-model", question=task.question, tool=tool, run_id=run_id,
        api_key="sk-test", **kwargs,
    ))


def test_agent_rejects_an_answer_without_a_successful_tool_call(tmp_path):
    client = QueueClient(_answer_response())
    result = _run(client, tmp_path, run_id="no-tool")

    assert result.status == "no_tool"
    assert result.tool_calls == 0 and result.requests == 1
    assert result.tags == ["no_tool"]


def test_agent_allows_no_tool_mode_when_explicitly_disabled(tmp_path):
    client = QueueClient(_answer_response())
    result = _run(client, tmp_path, run_id="no-tool-allowed", require_tool=False)

    assert result.status == "answered"
    assert result.tags == []


def test_agent_honours_retry_after_and_recovers_from_a_gateway_throttle(tmp_path):
    task = TASKS[0]
    client = QueueClient(
        _rate_limit_response("0"),
        _tool_response(task.sql),
        _answer_response(),
    )
    result = _run(client, tmp_path, run_id="throttled")

    assert result.status == "answered"
    assert result.requests == 3 and result.tool_calls == 1
    assert "rate_limited" in result.tags


def test_agent_gives_up_after_repeated_gateway_throttles(tmp_path):
    client = QueueClient(*(_rate_limit_response("0") for _ in range(7)))
    result = _run(client, tmp_path, run_id="throttled-out")

    assert result.status == "rate_limited"
    assert result.requests == 7 and result.final_text is None


def test_injected_429_without_retry_after_is_not_retried_as_a_throttle(tmp_path):
    task = TASKS[0]
    client = QueueClient(
        _rate_limit_response(None),
        _tool_response(task.sql),
        _answer_response(),
    )
    result = _run(client, tmp_path, run_id="injected-429")

    assert result.status == "answered"
    assert result.requests == 3
    assert "rate_limited" not in result.tags
    assert "http_error" in result.tags


def test_harness_client_timeout_allows_slow_workers(tmp_path):
    from scripted_model import ScriptedModel

    gw = Gateway(tmp_path, ScriptedModel(q=1.0))
    client = gw.client()
    try:
        assert client.timeout.connect == CLIENT_TIMEOUT.connect == 5.0
        assert client.timeout.read == CLIENT_TIMEOUT.read == 120.0
    finally:
        asyncio.run(client.aclose())
        gw.close()
