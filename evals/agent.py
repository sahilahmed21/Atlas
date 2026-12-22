"""Reference SQL agent: a plain tool-calling loop over the gateway's OpenAI-compatible API.

Every request carries run/step headers so the gateway records (or replays) the run. The step
counter advances on every recorded response, including an upstream failure: a failed step is part
of the recorded history and a retry must not collide with it. A gateway refusal that carries
Retry-After (throttle, recorder busy) was never recorded, so it is resent at the same step.
"""

from __future__ import annotations

import asyncio
import json
import random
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
MAX_RATE_LIMIT_RETRIES = 6
MAX_BACKOFF_S = 60.0
MAX_TRANSPORT_RETRIES = 2  # client timeouts / connection failures in a row


def _backoff_s(base_s: float, attempt: int) -> float:
    """Exponential backoff with jitter, capped so a bad provider cannot stall a run forever."""
    return min(MAX_BACKOFF_S, base_s * 2 ** (attempt - 1)) * random.uniform(0.8, 1.2)


def _gateway_retry_after(res: httpx.Response) -> float | None:
    """Retry-After from a gateway throttle, or None for a recorded/injected fault.

    Injected 429 faults are recorded as normal steps and deliberately have no Retry-After header;
    retrying them would change the deterministic failure the eval asked for.
    """
    if res.status_code not in (429, 503):
        return None
    raw = res.headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        seconds = 1.0
    return max(0.0, min(seconds, MAX_BACKOFF_S))


@dataclass
class AgentResult:
    final_text: str | None
    status: str  # answered | no_tool | max_steps | http_error | replay_error | provider_error
    #             | rate_limited | gateway_unavailable | client_timeout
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
    require_tool: bool = True,
    temperature: float = 0,
    seed: int | None = None,
) -> AgentResult:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": question},
    ]
    tags: list[str] = []
    tool_calls = http_errors = provider_errors = requests = turns = rate_limits = 0
    successful_tool_calls = step = transport_errors = 0
    while turns < max_steps:
        requests += 1
        if pacer is not None and mode == "record":
            await pacer()
        headers = {"Authorization": f"Bearer {api_key}", "x-atlas-mode": mode,
                   "x-atlas-run-id": run_id, "x-atlas-step": str(step)}
        if fault_seed is not None and mode == "record":
            headers["x-atlas-fault-seed"] = str(fault_seed)
            headers["x-atlas-fault-rate"] = str(1.0 if fault_rate is None else fault_rate)
        body = {"model": model, "messages": messages, "tools": TOOLS, "tool_choice": "auto",
                "temperature": temperature, "user": user_tag or run_id}
        if seed is not None:  # omitted when unset, so older recordings still replay
            body["seed"] = seed
        try:
            res = await client.post("/v1/chat/completions", headers=headers, json=body)
        except httpx.TransportError as exc:
            # The gateway may or may not have recorded the step: resend the SAME step. A recorded
            # one is served back unchanged, an unrecorded one runs now.
            reason = ("client_timeout" if isinstance(exc, httpx.TimeoutException)
                      else "gateway_unavailable")
            tags.append(reason)
            transport_errors += 1
            if transport_errors > MAX_TRANSPORT_RETRIES:
                return AgentResult(None, reason, requests, tool_calls, _uniq(tags))
            if mode == "record":
                await asyncio.sleep(_backoff_s(provider_backoff_s, transport_errors))
            continue
        transport_errors = 0
        retry_after = _gateway_retry_after(res)
        if retry_after is not None:
            # The gateway refused before recording anything (throttle or recorder busy): resend the
            # SAME step. Advancing would leave a hole in the recorded run and break replay.
            reason = "rate_limited" if res.status_code == 429 else "gateway_unavailable"
            tags.append(reason)
            rate_limits += 1
            if rate_limits > MAX_RATE_LIMIT_RETRIES:
                return AgentResult(None, reason, requests, tool_calls, _uniq(tags + [reason]))
            if mode == "record":
                jitter = random.uniform(0, min(0.25, retry_after * 0.1))
                await asyncio.sleep(retry_after + jitter)
            continue
        step += 1  # every other response in record mode is a recorded step
        rate_limits = 0
        code = _provider_error_code(res)
        if code is not None:  # the real provider failed (not an injected fault): retry, do not count a turn
            tags.append(f"provider_{code}" if code else "provider_error")
            provider_errors += 1
            if provider_errors > MAX_PROVIDER_RETRIES:
                return AgentResult(None, "provider_error", requests, tool_calls,
                                   _uniq(tags + ["provider_error"]))
            if mode == "record":
                await asyncio.sleep(_backoff_s(provider_backoff_s, provider_errors))
            continue
        provider_errors = 0
        turns += 1
        try:
            if res.status_code != 200:
                raise ValueError(f"http {res.status_code}")
            message = _assistant_message(res.json())
            http_errors = 0
        except (ValueError, KeyError, IndexError, TypeError):
            if mode == "replay":  # a replay that cannot be served is a divergence, not a retry
                return AgentResult(None, "replay_error", requests, tool_calls, tags + ["replay_error"])
            tags.append("http_error" if res.status_code != 200 else "malformed_response")
            http_errors += 1
            if http_errors >= MAX_CONSECUTIVE_HTTP_ERRORS:
                return AgentResult(None, "http_error", requests, tool_calls, _uniq(tags + ["http_error"]))
            continue

        calls = message.get("tool_calls")
        if not calls:
            if require_tool and successful_tool_calls == 0:
                return AgentResult(message.get("content"), "no_tool", requests, tool_calls,
                                   _uniq(tags + ["no_tool"]))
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
            else:
                successful_tool_calls += 1
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": output})
    return AgentResult(None, "max_steps", requests, tool_calls, _uniq(tags + ["max_steps"]))


def _assistant_message(body: Any) -> dict[str, Any]:
    """The reply's message, or an error: a shape the loop cannot read is the model's failure."""
    message = body["choices"][0]["message"]
    if not (isinstance(message, dict)
            and isinstance(message.get("content"), str | None)
            and isinstance(message.get("tool_calls"), list | None)
            and all(isinstance(c, dict) for c in message.get("tool_calls") or [])):
        raise ValueError("malformed assistant message")
    return message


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
    if match and match.group(1) == "400":
        return None  # the conversation itself was refused (e.g. too long): scored, not an outage
    return match.group(1) if match else ""


def _uniq(tags: list[str]) -> list[str]:
    return list(dict.fromkeys(tags))
