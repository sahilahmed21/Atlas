# Agent flight recorder

The gateway can record every LLM call an agent makes (a *run*), replay the run byte-for-byte without calling a model, and inject seeded faults. Recording is off unless `ATLAS_RECORDER_DB` is set and the tenant has `record_allowed: true`.

The recorder is the core of Atlas, not a side feature. It sits on the same path as normal gateway traffic and uses the same tenant, auth, routing, metrics, and tracing machinery.

## Request headers (on `POST /v1/chat/completions`)

| Header | Meaning |
| --- | --- |
| `x-atlas-mode` | `live` (default, no recording), `record`, or `replay` |
| `x-atlas-run-id` | 1-128 chars of `A-Z a-z 0-9 . _ : / -`. Required for record/replay. Namespaced per tenant. |
| `x-atlas-step` | Non-negative integer, required for record/replay. The client owns step numbering. |
| `x-atlas-fault-seed` | Integer. Record mode only (`400` otherwise; ignored in replay). |
| `x-atlas-fault-rate` | `0..1`, default `0.25`. |

The body is forwarded to the worker unchanged (`tools`, `tool_calls`, `content: null`, any OpenAI field) after gateway-level JSON validation: a dict with a string `model`, a non-empty `messages` list with a string `role` per item, and an optional boolean `stream`. The request is hashed as canonical JSON (`sort_keys=True`, compact separators, `ensure_ascii=False`, SHA-256 hex).

Request bodies are capped at **1 MiB** by the gateway. Oversized bodies return `413 request_too_large` before auth or routing.

## Behaviour

| Situation | Result |
| --- | --- |
| Record, new step | Call the worker, store the step, return the response (sets `x-atlas-run-id`, `x-atlas-step`). The step is committed before the non-stream response is returned. Streams commit via `_commit_stream` when the upstream ends or fails. |
| Record, same step + same request again | Served from the store; the worker is **not** called again (idempotent retry). `x-atlas-replay: 1`. |
| Record, same step + different request | `409 run_step_conflict`; the original is untouched. |
| Record, step in a closed run | `409 run_closed` (already-recorded steps are still served). |
| Replay, matching step | Stored bytes, status, and (for streams) SSE events. The worker client is never touched. `x-atlas-replay: 1`. |
| Replay, step missing | `404 replay_step_missing` with `run_id`, `step`, and `run_status` (`incomplete` means a step was lost). |
| Replay, request differs | `409 replay_divergence` with `step`, `expected_hash`, `actual_hash`. |
| Upstream failure while recording | Non-stream `httpx.HTTPError` / `ValueError` is recorded as `502` (`outcome="error"`), and an upstream stream error commits the truncated buffered chunks (`status=200`, `outcome="error"`) unless overflowed, so replay reproduces it. |
| Recorder unavailable / queue full | `503 recorder_unavailable` (`RecorderBusy` when the queue reaches `max_queue=1000`, or a DB error), counted in `atlas_recorder_errors_total{kind}`. |
| Client disconnects mid-stream, or stream exceeds `ATLAS_RECORD_MAX_BYTES` | The live client is unaffected; `mark_incomplete` marks the run `incomplete` and replay of the missing step returns `404`. `mark_incomplete` is non-blocking from the request path. |

Faults (`fault_for(seed, step, rate)` in `platform/recorder/recording.py`, a pure SHA-256-based function): `rate_limit` (429), `server_error` (503), `timeout` (504), `malformed_json`, `truncated_stream`. They replace the worker call, are stored with `fault=<kind>`, `worker_id="fault"`, `outcome="fault"`, and replay needs no seed. A latency-spike fault is deliberately not offered: it depends on wall-clock time and cannot be byte-identical.

## Run API (tenant-scoped, `record_allowed` required)

- `GET /atlas/runs/{run_id}?limit=50&after_step=0`: status (`open|closed|incomplete`), `created_at`, and per-step summaries (`step`, `req_hash`, `resp_status`, `is_stream`, `worker_id`, `ttft_ms`, `completion_ms`, `prompt_tokens`, `completion_tokens`, `fault`, `outcome`, `ts`). **No `req_body` or `resp_body`.**
  - `limit` is bounded; `limit=0` returns no steps.
  - The response includes `has_more` and `next_step` so a client can page deterministically.
- `POST /atlas/runs/{run_id}/end`: `open -> closed`. An `incomplete` or already `closed` run stays as-is. `404` if unknown.

## Storage (`ATLAS_RECORDER_DB`, one SQLite file, WAL)

- `runs(tenant_id, run_id, created_at, status)` PK `(tenant_id, run_id)`, `WITHOUT ROWID`, index `runs_by_created(tenant_id, created_at)`.
- `steps(tenant_id, run_id, step, req_hash, req_body, resp_status, resp_body, is_stream, worker_id, ttft_ms, completion_ms, prompt_tokens, completion_tokens, fault, outcome, ts)` PK `(tenant_id, run_id, step)`, `WITHOUT ROWID`, FK to `runs` `ON DELETE CASCADE`, index `steps_by_run(tenant_id, run_id, step)`.
- One writer thread (`atlas-recorder`) owns the SQLite connection (`PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`). Schema version is tracked with `PRAGMA user_version` and migrated forward. Version 2 adds the step index used by pagination.
- Group commit (`MAX_BATCH=128`) folds queued operations into one `BEGIN IMMEDIATE` transaction with per-write `SAVEPOINT w` isolation so one failing write (e.g., `StepConflict`) does not roll back neighbouring writes.
- `close()` stops accepting new work, drains the queue with a bounded timeout, then closes the writer thread.
- Token accounting (`usage_from_json` / `usage_from_sse` in `platform/recorder/recording.py`): if `total_tokens > prompt_tokens + completion_tokens` (e.g., providers that bill reasoning tokens in `total_tokens` outside `completion_tokens`), `completion_tokens` is recorded as `total_tokens - prompt_tokens`.
- Stored runs contain prompt and response text, so they are the only content store: events, metrics, and traces never carry it.
- Retention: `python platform/recorder/purge.py <db> <days>` deletes runs (and cascaded steps) older than `days`, safe while the gateway runs.

## Configuration

| Env var | Meaning |
| --- | --- |
| `ATLAS_RECORDER_DB` | Path to the SQLite file; unset = recording disabled (`400 recording_disabled`). |
| `ATLAS_RECORD_MAX_BYTES` | Per-stream recording cap (default `8388608` = 8 MiB). |
| `ATLAS_ALLOW_QUERY_KEY=1` | Demo only: accept `?api_key=` on `/atlas/snapshot` and `/atlas/events` (the dashboard's `EventSource` cannot set headers). Off by default. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` / `ATLAS_OTEL_CONSOLE=1` | Configure the `TracerProvider` for gateway spans (`atlas.chat_completions` with `atlas.tenant_id`, `atlas.strategy`, `atlas.worker_id`, `atlas.cache_signal`, `atlas.outcome`, plus GenAI attributes). Off by default. |
| `api_key_env` in `workers.yaml` | Name of the env var holding a worker's upstream API key; resolved once at startup, and the gateway refuses to start (`RuntimeError`) if unset. |

## Recording overhead (measured)

`python benchmarks/recorder_overhead.py [concurrent_runs] [steps]` runs in-process ASGI with an instant fake upstream (`InstantUpstream`), isolating gateway + SQLite cost only (no network, no real model) on a Windows laptop:

| Session / implementation | 1 run (added p50) | 10 concurrent runs (added p50) | 50 concurrent runs (added p50) | Source |
| --- | --- | --- | --- | --- |
| Initial serial commit (single run) | +0.7 ms | +37 ms | +105 ms | Historical estimate without stored raw output; superseded and **not claimed** |
| Serial commit (3 steps, 5 repeats median) | +0.695 ms | +14.421 ms | +79.754 ms | `results/real/group_commit.json` |
| Group commit (`MAX_BATCH=128`, 5 repeats median) | +0.652 ms | +16.021 ms | +76.700 ms | `results/real/group_commit.json`; current comparison |

Group commit collapsed 200 writes at 50 concurrent runs into **4 transactions**, yet added p50 stayed unchanged within noise because the bottleneck in this in-process benchmark is per-request event-loop CPU, not SQLite commit latency. Latency also moves ~2.5x across sessions on the same machine, so quote the range and method rather than one point number. A real model call (hundreds of ms or more) dominates these numbers at low concurrency.

## Limits

- One gateway replica per recorder file. RPM, `loads`, `prefix_owners`, and `RequestEventLog` are also process-local.
- A worker call whose response is lost before commit (process crash, or a commit failure after the call) is not recoverable: the client's retry calls the worker again.
- Two concurrent identical steps may both reach the worker; the loser is answered with the winner's stored response (`stored.resp_body != resp.body`).
- Replay guarantees byte-identical *gateway* output. An agent's final answer is identical only if the agent itself is deterministic given those responses (a changed request shows up as `409 replay_divergence`).
- A hard process kill can leave a run `open`; closure is best-effort in `finally`.

## Eval harness (`evals/`)

`python evals/demo.py` runs the whole loop offline (16 tasks x `k=6` = 96 trials, `ScriptedModel(q=0.8)` baseline vs `ScriptedModel(q=0.5)` candidate).

- `evals/dataset.py`: seeded synthetic SQLite sales DB (`DEFAULT_SEED=20261103`, 120 customers, 800 orders).
- `evals/tasks.py`: 32 SQL tasks (`TASKS`), `ground_truth`, `tie_margins`, deterministic `grade` (strict) and `grade_normalized` (forgives presentation), versioned by `GRADER_VERSION`.
- `evals/sql_tool.py`: read-only SQLite `SqlTool` (`?mode=ro`, `PRAGMA query_only=ON`, authorizer allowing SELECT/READ/FUNCTION/RECURSIVE only, progress handler timeout, `max_rows=50`).
- `evals/agent.py`: `run_agent` reference tool-calling loop (`temperature=0` unless set, optional per-trial `seed`, `tool_choice="auto"`; a client timeout or connection failure resends the same step, then ends as `client_timeout` / `gateway_unavailable`). A final answer is rejected as `no_tool` unless at least one `run_sql` call succeeded. Step counter advances on every recorded response. Gateway refusals (`429` throttle, `503 recorder_unavailable`) carry `Retry-After`, were never recorded, and are resent at the **same** step with bounded, jittered backoff (`MAX_RATE_LIMIT_RETRIES=6`; status `rate_limited` / `gateway_unavailable`); advancing would leave a hole that breaks replay (`results/replay-gap/`). A real provider `502 upstream_error` is recorded and retried at the next step up to `MAX_PROVIDER_RETRIES=6` (`status="provider_error"`), and malformed/non-retryable HTTP responses abort after `MAX_CONSECUTIVE_HTTP_ERRORS=3`.
- `evals/pacing.py`: `Pacer(rpm)` async spacing (`60/rpm` seconds) to stay under provider RPM caps.
- In record mode the gateway runs one attempt per (tenant, run, step) at a time: a resend that arrives while the first attempt is still running waits for it and is served its recorded bytes. This holds within one gateway process.
- `evals/runner.py`: `run_eval` (`k` trials per task, bounded `concurrency`, one recorded run per trial, closes the run via `/atlas/runs/{run_id}/end` in a `finally` block). One trial's exception never aborts the eval, and infrastructure outcomes can be retried (`infra_retry_max`) and are never scored (`report.UNSCORED`).
- `evals/store.py`: `ResultStore` SQLite table `results` (outcomes and tags only; step bodies stay in `Recorder`).
- `evals/stats.py` & `evals/report.py`: unbiased `pass_at_k` / `pass_hat_k`, `cluster_bootstrap_ci` (resampling tasks, not trials), `paired_delta_ci`, `summarize` (excludes unscored runs from `per_task_counts` and reports them in `unscored`, `provider_errors` and `tasks_dropped`), `cost_latency`.
- `evals/gate.py`: `compare` paired regression gate (fails only when the 95% CI of the per-task `pass^k` delta is entirely below zero; tasks with fewer than k scored trials are skipped and listed) and `first_divergence` (finds the first step whose `req_hash` differs).
- `evals/scripted_model.py`: deterministic offline stand-in (`ScriptedModel`) used to validate the pipeline (`demo.py` and tests). **Its numbers say nothing about any real model.**

### Real-provider connectivity spike (`evals/spike.py`)

`evals/spike.py` tested a real OpenAI-compatible provider (`gemini-3.5-flash` via Gemini's OpenAI endpoint, `GEMINI_API_KEY` via `api_key_env`, 3 tasks x 2 trials, paced at `RPM=5`, `MAX_REQUESTS=40`; the cap is now hard, checked before every request, and tripping it writes the completed runs plus a `stopped_early` block). Result in `results/real/spike.json`: 39 requests, 27 HTTP 429 rate-limit errors; 3 trials answered and passed (`customers_in_north` trials 0-1, `customers_in_south` trial 0), 3 stopped on `provider_error`; `repeat_runs_differ` was `true` on all 3 tasks, which means nothing: it compared request hashes, which differ per trial by construction (it now compares replies). The current script also emits a `reliability` block (`pass@1`, `pass^k`, `pass_hat_k`), step/wall latency percentiles, token totals, and optional cost when `PRICE_IN_PER_MTOK` / `PRICE_OUT_PER_MTOK` are set. This was a free-tier connectivity spike, **not** a full real-model eval. A real-model eval with `k>=8` and a taxonomy remains open. Gate power on synthetic outcomes is in `results/gate-calibration/`.

## Tests

CI runs `.github/workflows/ci.yml`:

```powershell
python -m pytest platform workers benchmarks evals lab -q
```

The suite covers recorder durability, group commit, savepoints, fault determinism, SSE passthrough/replay, tenant isolation, admin metrics, body limits, run pagination, upstream env auth, OTel tracing, and eval pipeline/provider-error handling. See the [runbook](RUNBOOK.md) for local commands.
