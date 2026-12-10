# Phase 0: read-only audit, explained

Date: 2026-12-10. Branch `agent-recorder-evals` @ `5669742` plus the uncommitted working tree.
Raw evidence: `results/phase0/` (see its README for the exact commands).

## 1. What is true today (verified by running it)

| Claim in README/CLAIMS | Verdict | Evidence |
| --- | --- | --- |
| Offline suite is green | **TRUE**, on the uncommitted tree too | `pytest_full.txt`: 188 passed. `ruff.txt`: clean |
| Byte-identical replay, zero model calls (96/96) | **TRUE, with a boundary the docs miss** | `demo.json`: `replay_identical: true`, `model_calls_during_replay: 0`. It holds only when nothing unrecorded happened during recording (see finding F1) |
| pass@1 vs pass^k with task-level bootstrap CIs | **TRUE** (scripted model) | `demo.json`: pass@1 0.8125 [0.75, 0.885], pass^6 0.3125 [0.125, 0.5625] |
| Paired gate catches a regression | **TRUE, but the demo flatters it** | gate delta -0.3125, CI [-0.5625, -0.125]. See F3 |
| 50 concurrent runs do not contaminate each other | **TRUE** | `platform/gateway/test_gateway_record_replay.py:228` |
| Phase 1/3/5-live/8 serving numbers | **TRUE**, they match the CSVs exactly | `results/phase1/naive_load.csv`, `phase3/vllm_load.csv`, `phase5-live/…`, `phase8/gate_matrix_live.csv` |
| Recorder overhead 0.695 ms @1, 76.7 ms @50 | **MISLABELED** | 0.695 is the *before*-group-commit column; *after* is 0.652. p95 deltas at 1 run are negative (-0.879 / -1.189 ms), so sub-ms overhead is below the noise floor. See F4 |
| Spike: "3 passed, 5 provider_error … 8 trials" (`docs/CLAIMS.md:21`) | **FALSE** | `results/real/spike.json` holds 6 runs: 3 passed, 3 `provider_error`. `docs/AGENT_RECORDER.md` is correct; CLAIMS is not |

## 2. Findings, ranked

**F1. Replay breaks if the gateway throttled during recording (correctness, pre-existing).**
`platform/gateway/app.py:585` serves or records the step, then `:599` applies RPM. A 429 from the
RPM check is returned *without being recorded*. The agent advances its step counter before every
request (`evals/agent.py:98`), so step N is never written. On replay, nothing is throttled (replay
returns before line 599), the agent's step N is the request that was step N+1 during recording,
and the replay fails. Repro: `python results/phase0/repro_throttle_gap.py .` → recorded steps
`[0, 2]`, replay `replay_error`. A `RecorderBusy` 503 creates the same gap.
The uncommitted Retry-After change did not cause this (the old code also advanced the step on a
429), and its new tests (`evals/test_agent_hardening.py`) never replay a throttled run.
The demo never triggers it because the harness sets `rpm_limit: 1000000` (`evals/harness.py`).

**F2. `spike.py`'s "hard" request cap is soft, and hitting it discards all results (budget risk).**
`evals/spike.py:88-89` checks the cap only *between* runs, so one run can overshoot by up to
`max_steps` × retries. It then `raise SystemExit` inside `main()`, so the `spike.json` write at the
bottom never runs: you pay for the requests and keep nothing. Matters before any paid run.

**F3. The demo gate uses common random numbers, so the gate looks stronger than it is.**
Baseline `ScriptedModel(q=0.8, seed=3)` and candidate `q=0.5, seed=3` (`evals/demo.py:62-63`) seed
the RNG identically per (trial, task) (`evals/scripted_model.py:41-42`). Every candidate success is
also a baseline success: the two runs are perfectly coupled. Real baseline-vs-candidate runs are
not coupled like that, so the delta's variance is larger. The gate's false-positive rate and power
have never been measured (README already says "no gate power analysis").

**F4. The overhead claim mixes columns and over-states precision.** See table. The honest
statement: "at 1 concurrent run the added latency is below what this benchmark can resolve; at 50
it is ~77-80 ms p50, unchanged by group commit." 3 steps × 5 repeats is a small sample.

**F5. Docs are ahead of commits.** README, AGENT_RECORDER, and RUNBOOK already describe the
uncommitted agent behaviour (`no_tool`, Retry-After). CI has never run that code. Minor:
`spike.py:137` defaults to `gemini-3.8-flash`, while the stored artifact and docs say
`gemini-3.5-flash`.

**F6. Environment.** The project `.venv` python is blocked by Windows Application Control. System
Python 3.12.10 (same as CI) works. WSL is present but was not needed.

## 3. Decisions made in this phase (and why)

- **Ran code instead of reading docs.** Every verdict above comes from a command or a file:line.
- **Wrote no fixes.** Phase 0 is read-only. Even F2 (a two-line fix) waits, so that Phase 1 starts
  from a clean, agreed baseline.
- **Kept the repro script in `results/phase0/`** rather than scratch space, so the claim "replay
  breaks under throttling" can be rerun by anyone. It becomes a regression test in Phase 1.
- **Did not commit your uncommitted work.** It is yours to review. Note it is green.

Rejected: auditing the GPU experiments by rerunning them (no free T4 needed for an audit, and the
CSVs already match the claims); a coverage report (counts lines, not correctness; F1 sits in
well-covered code).

## 4. What an expert would attack

1. "Your 96/96 replay is trivially true: deterministic scripted model, no throttling, no
   concurrency faults. Show me replay of a run that hit a 429." → F1, today it fails.
2. "pass^6 with n=k=6 is just 'did all 6 pass', a 0/1 per task. With 16 tasks your CI has 17
   possible values. What does the CI even mean?"
3. "Percentile bootstrap over 16 clusters under-covers. Did you check coverage?"
4. "Your gate demo is coupled (F3). What is the false-positive rate on two runs of the *same*
   model with *different* seeds?"
5. "Is your 'gateway overhead' the recorder or FastAPI's event loop? A negative p95 means you
   measured noise."
6. "Where is the real model?" Still the biggest gap for an agent-reliability profile.

## 5. Proposed Phase 1 (max 3 deliverables, waiting on your OK)

1. **Fix F1 + regression test**: record-then-replay of a throttled run must be identical. The
   design choice is part of the grill (see Q2).
2. **Gate calibration study (offline, free)**: false-positive rate and power of the paired gate
   with *independent* seeds, across task counts and effect sizes. Raw CSV in `results/phase1-gate/`.
   This turns "no gate power analysis" into a measured, honest number.
3. **Correct the docs**: CLAIMS spike row (F-table), overhead row (F4), and spike cap (F2) fixed
   or documented.

Candidate Phase 2 (ask first): a real-model pass^k on a local small model (e.g. Qwen2.5-1.5B via
an OpenAI-compatible llama.cpp server on the 3050), $0 spend. That closes the largest gap.
