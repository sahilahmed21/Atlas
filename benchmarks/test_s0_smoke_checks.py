"""S0 smoke check logic against a fake vLLM, so a Kaggle run does not fail on script bugs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import s0_gpu_smoke as s0  # noqa: E402


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://fake")


def _fake_vllm(*, reset_works: bool = True, override: int = 1000) -> httpx.Client:
    state = {"queries": 0, "hits": 0, "seen": set()}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/metrics":
            return httpx.Response(200, text=(
                f'vllm:cache_config_info{{num_gpu_blocks_override="{override}"}} 1.0\n'
                f'vllm:prefix_cache_queries_total{{engine="0"}} {state["queries"]}.0\n'
                f'vllm:prefix_cache_hits_total{{engine="0"}} {state["hits"]}.0\n'
            ))
        if request.url.path == "/reset_prefix_cache":
            if reset_works:
                state["seen"].clear()
            return httpx.Response(200)
        prompt = json.loads(request.content)["messages"][0]["content"]
        cached = 96 if prompt in state["seen"] else 0
        state["seen"].add(prompt)
        state["queries"] += 100
        state["hits"] += cached
        return httpx.Response(200, json={"usage": {
            "prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": cached}}})

    return _client(handler)


def test_cache_checks_pass_on_a_well_behaved_engine():
    http = _fake_vllm()

    s0.check_block_override(http, 1000)
    s0.check_hit_counter(http, "p")
    s0.check_reset(http, "p")


def test_reset_that_keeps_the_cache_fails():
    http = _fake_vllm(reset_works=False)
    s0.check_hit_counter(http, "p")

    with pytest.raises(AssertionError, match="reuse after reset"):
        s0.check_reset(http, "p")


def test_wrong_block_override_fails():
    with pytest.raises(AssertionError, match="not in"):
        s0.check_block_override(_fake_vllm(override=5), 1000)


@pytest.mark.parametrize("control, forced, ok", [(2, 48, True), (48, 48, False), (2, 2, False)])
def test_ignore_eos_needs_a_short_control_and_a_full_forced_run(control, forced, ok):
    def handler(request: httpx.Request) -> httpx.Response:
        n = forced if json.loads(request.content).get("ignore_eos") else control
        return httpx.Response(200, json={"usage": {"completion_tokens": n}})

    if ok:
        s0.check_ignore_eos(_client(handler))
    else:
        with pytest.raises(AssertionError):
            s0.check_ignore_eos(_client(handler))


def test_report_without_gpus_stays_not_run_and_records_failures():
    report = s0.Report()
    assert {c["status"] for c in report.checks.values()} == {"NOT RUN"}

    report.check("ignore_eos_through_gateway", lambda: s0.require(False, "boom") or "")

    assert report.checks["ignore_eos_through_gateway"]["status"] == "FAIL"
    assert not report.passed
