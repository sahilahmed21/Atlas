"""Reference SQL agent: a plain tool-calling loop over the gateway's OpenAI-compatible API.

Every request carries run/step headers so the gateway records (or replays) the run. The step
counter advances on every HTTP request, including retries after an upstream failure: a failed
step is part of the recorded history and a retry must not collide with it.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from dataset import SCHEMA
from sql_tool import SqlTool

SYSTEM = (
    "You answer questions about a sales database using the run_sql tool (SQLite, read-only).\n"
    f"Schema:\n{SCHEMA}\n"
    "Run queries as needed. When you know the answer, reply with a final line: ANSWER: <value>"
)
TOOLS = [{
    "type": "function",
    "function": {
        "name": "run_sql",
        "description": "Run one read-only SQL SELECT statement and get rows back as JSON.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]},
    },
}]
MAX_CONSECUTIVE_HTTP_ERRORS = 3
MAX_PROVIDER_RETRIES = 6  # consecutive real provider errors before the run is abandoned


@dataclass
class AgentResult:
    final_text: str | None
    status: str  # answered | max_steps | http_error | replay_error
    requests: int
    tool_calls: int
    tags: list[str] = field(default_factory=list)


async def run_agent(
    client: httpx.AsyncClient,
    *,
    model: str,
    question: str,
    tool: SqlTool,
    run_id: str,
    api_key: str,
    max_steps: int = 8,
    mode: str = "record",
    user_tag: str | None = None,
    fault_seed: int | None = None,
    fault_rate: float | None = None,
    pacer: Any = None,
    provider_backoff_s: float = 5.0,
) -> AgentResult:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": question},
    ]
    tags: list[str] = []
    tool_calls = http_errors = provider_errors = requests = turns = 0
    while turns < max_steps:
        step, requests = requests, requests + 1  # the step number advances on every request
        if pacer is not None and mode == "record":
            await pacer()
        headers = {"Authorization": f"Bearer {api_key}", "x-atlas-mode": mode,
                   "x-atlas-run-id": run_id, "x-atlas-step": str(step)}
        if fault_seed is not None and mode == "record":
            headers["x-atlas-fault-seed"] = str(fault_seed)
            headers["x-atlas-fault-rate"] = str(1.0 if fault_rate is None else fault_rate)
        res = await client.post(
            "/v1/chat/completions", headers=headers,
            json={"model": model, "messages": messages, "tools": TOOLS, "tool_choice": "auto",
                  "temperature": 0, "user": user_tag or run_id},
        )
        code = _provider_error_code(res)
        if code is not None:  # the real provider failed (not an injected fault): retry, do not count a turn
            tags.append(f"provider_{code}" if code else "provider_error")
            provider_errors += 1
            if provider_errors > MAX_PROVIDER_RETRIES:
                return AgentResult(None, "provider_error", requests, tool_calls,
                                   _uniq(tags + ["provider_error"]))
            if mode == "record":
                await asyncio.sleep(provider_backoff_s * provider_errors)
            continue
        provider_errors = 0
        turns += 1
        try:
            if res.status_code != 200:
                raise ValueError(f"http {res.status_code}")
            message = res.json()["choices"][0]["message"]
            http_errors = 0
        except (ValueError, KeyError, IndexError):
            if mode == "replay":  # a replay that cannot be served is a divergence, not a retry
                return AgentResult(None, "replay_error", requests, tool_calls, tags + ["replay_error"])
            tags.append("http_error" if res.status_code != 200 else "malformed_response")
            http_errors += 1
            if http_errors >= MAX_CONSECUTIVE_HTTP_ERRORS:
                return AgentResult(None, "http_error", requests, tool_calls, _uniq(tags + ["http_error"]))
            continue

        calls = message.get("tool_calls")
        if not calls:
            return AgentResult(message.get("content"), "answered", requests, tool_calls, _uniq(tags))
        messages.append(message)
        for call in calls:
            tool_calls += 1
            try:
                sql = json.loads(call["function"]["arguments"])["sql"]
                output = tool.run(sql)
            except (ValueError, KeyError, TypeError):
                tags.append("bad_tool_args")
                output = json.dumps({"error": "invalid tool arguments"})
            if '"error"' in output:
                tags.append("tool_error")
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": output})
    return AgentResult(None, "max_steps", requests, tool_calls, _uniq(tags + ["max_steps"]))


def _provider_error_code(res: httpx.Response) -> str | None:
    """'429' / '503' for a real upstream failure relayed by the gateway, '' when the code is
    unknown, None when the response is not a provider error. Injected faults are not provider
    errors: the gateway returns them directly (429/503/504 or a 200 with a broken body)."""
    if res.status_code != 502:
        return None
    try:
        err = res.json()["error"]
    except (ValueError, KeyError, TypeError):
        return None
    if err.get("type") != "upstream_error":
        return None
    match = re.search(r"Worker error: (\d+)", err.get("message", ""))
    return match.group(1) if match else ""


def _uniq(tags: list[str]) -> list[str]:
    return list(dict.fromkeys(tags))
