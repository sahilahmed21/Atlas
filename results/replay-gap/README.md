# Replay after a gateway refusal (Phase 1, deliverable 1)

Bug (found in the Phase 0 audit, F1): a request the gateway refused before recording (RPM 429,
recorder-busy 503) still advanced the agent's step counter, which left a hole in the recorded run,
so replay failed at the hole.

Rerun: `python results/phase0/repro_throttle_gap.py .` (throttles the 2nd request once, then
replays the run without a model).

| | recorded steps | replay status |
| --- | --- | --- |
| `before_fix.txt` (commit `6152d73`) | `[0, 2]` | `replay_error` |
| `after_fix.txt` | `[0, 1]` | `answered`, same final text |

Contract after the fix: **a gateway response with `Retry-After` was not recorded; the client
resends the same step.** Recorded responses (model output, injected faults, relayed upstream 502s)
never carry `Retry-After`, so they advance the step.

Regression tests: `evals/test_replay_after_gateway_refusal.py` (throttle and recorder failure,
both record then replay with a model that raises if called), plus a `Retry-After` assertion in
`platform/gateway/test_gateway_record_replay.py::test_recorder_failure_is_a_503_not_a_silent_loss`.

Boundary: this covers refusals the gateway itself makes. A client-side timeout (the request may or
may not have been recorded) is not handled: `run_agent` raises, and because `evals/runner.py`
gathers trials without `return_exceptions`, the exception aborts the whole eval. Logged as an open
finding in `NEXT_PHASES.md`, not fixed here.
