# Atlas Lab: approved architecture (2026-12-22)

Evidence for every "why" is in `core-issues-research.md`. Keep the implementation small.

## Goal
Make Atlas produce research results that are valid even when negative: routing (prefix-aware vs
round robin under cache pressure and concurrency; load gate vs hot prefix) and real-model `pass^k`.
Plus a full UI application.

## Components
- **Lab** (`lab/`): FastAPI control plane, separate from the gateway, binds 127.0.0.1. Owns
  `lab.db`, `artifacts/<bundle_hash>/`, serves the built React app, proxies gateway
  `/atlas/snapshot` and `/atlas/events` with the Bearer key held server-side. Never measures.
- **Runner** (`python -m lab.runner run --spec S --out DIR [--blocks a-b] [--target kaggle|local]`):
  preflight, launches vLLM replicas and gateway, load generator, `/metrics` scrapes, writes bundle.
  Never touches `lab.db`.
- **Load generator**: open-loop Poisson arrivals, real TCP, one async httpx client; system-message
  prefixes; records times, `x-atlas-worker-id`, `x-atlas-cache-signal`.
- **Gateway**: role unchanged, focused fixes only.
- **UI**: React + Vite + TypeScript; API types generated from Lab OpenAPI. Pages: experiments list;
  editor with freeze and budget estimate; routing result (per-cell table, paired-diff chart with CI
  over A/A band, engine cache hits, verdict, validity, environment); eval results (pass@1, pass^k
  with CI, task x trial grid, failure tags, strict vs normalized, gate comparison); run inspector
  (steps, tool calls, faults, timing, diff of two runs); bundle import; live gateway.

## Decisions
1. Bundle = immutable, content-hashed unit of evidence.
2. Preregistration: spec (hypothesis, prediction, analysis rule, design) hashed and frozen before
   runs; DB trigger blocks edits; verdict only from Lab analysis of raw rows.
3. Pin KV with `--num-gpu-blocks-override`, same on both replicas; workload sized as ratio of it,
   resolved at runtime and recorded.
4. Fresh servers per block; shuffled cells (seeded); `/reset_prefix_cache`
   (`VLLM_SERVER_DEV_MODE=1`, loopback only) before every cell, verified by probe; A/A cell per block.
5. Engine counters are cache truth; router signal is only "router intent".
6. Router: break load ties by fewest owned prefixes, then hash of prefix key; gate uses in-flight
   requests; remove served-count decay; fix `app.state.loads = loads or {}`.
7. Verdict needs two GPUs; single time-shared GPU bundles are `exploratory`.
8. Evals: T>0 with per-trial seed; `provider_error`, `rate_limited`, `client_timeout`,
   `gateway_unavailable` are unscored; trials isolated (one exception never aborts the eval); resend
   same step after client timeout; gate skips and reports tasks with n<k.
9. Grader versioned; store strict AND normalized; spec picks primary.
10. Simulator only for placement tests with constant latency; Phase 5/7/8 latency results marked
    superseded.
11. CI runs every entrypoint `--help` in a subprocess plus a stub-backed runner smoke.

## Bundle v1
`manifest.json` (spec, spec_hash, runner version, git SHA + dirty, GPUs, driver, foreign processes,
per replica launch args / num_gpu_blocks / block_size / PID / start, model + tokenizer hash,
resolved workload), `cells.jsonl`, `requests.jsonl`, `engine_metrics.jsonl`, eval also
`eval_trials.jsonl` + `recorder.db`, `logs/` (20 MB cap). Write to `bundle.tmp-*`, `CHECKSUMS`,
atomic rename to `bundle-<hash>/`, `COMPLETE` marker.
Exit codes: 0 complete, 2 preflight fail (port busy, foreign GPU process, version/GPU mismatch,
dirty tree unless allowed), 3 validity abort, 130 cancelled, 1 crash.

## Specs
Routing: `hypothesis`; `prediction{metric,contrast,direction,threshold_pct,condition}`;
`analysis{unit: block, stat: median paired % diff, ci: bootstrap 95%, aa_rule: CI must exclude A/A}`;
`design{strategies: round_robin, prefix_aware margin 0, margin m; aa; workloads uniform|hot
(hot_share); prefix count as multiple of one replica's KV; prefix/suffix/output tokens with
ignore_eos; kv_blocks_per_replica; rates as fractions of calibrated capacity; requests_per_cell;
warmup_s; blocks>=5; seed}`; `environment{model,vllm_version,gpus,max_model_len}`;
`validity{max_error_pct,max_rate_deviation_pct,max_invalid_blocks}`. Capacity comes from a prior
calibration experiment (round-robin rate sweep) whose bundle hash the main spec references.
Eval: `arms[]{name,endpoint,model,quantization}`, `temperature`, `seed_base`, `tasks`, `k`,
`grader_primary`, `grader_version`, `infra_retry_max`, `comparison`, `prediction`.

## Lab API
Errors `{error:{code,message,details}}`. Non-loopback bind refuses to start without
`ATLAS_LAB_TOKEN`; token -> `POST /api/session` -> HttpOnly SameSite=Strict cookie.
- `POST/PATCH/GET /api/experiments` (PATCH drafts only, 409 `frozen`)
- `POST /api/experiments/{id}/freeze` idempotent, returns spec_hash + budget estimate
- `POST /api/experiments/{id}/jobs` local only, `Idempotency-Key` required; 409 `resource_busy`/`not_frozen`
- `POST /api/jobs/{id}/cancel` (SIGTERM then kill 30s); `GET /api/jobs/{id}/events` SSE of `progress.jsonl`
- `POST /api/bundles` zip, size cap; zip-slip, checksum, schema, spec_hash, duplicate-block checks;
  one transaction; 201 / 200 already imported / 422 / 409 `block_conflict`
- `GET /api/experiments/{id}/analysis`
- `GET /api/bundles/{hash}/runs/{run_id}` read-only recorder.db (`mode=ro&immutable=1`,
  `trusted_schema=OFF`), same shape as gateway `/atlas/runs`
- `GET /api/gateway/snapshot|events` proxy, 502 if down

`analyze(spec, rows) -> {cells, contrasts, aa_band, validity[], verdict}`, deterministic (seeded),
verdict CONFIRMED / REFUTED / INCONCLUSIVE / INVALID.

## lab.db (SQLite WAL, Lab only writer, foreign_keys ON, user_version)
experiments(id, kind, status draft|frozen|archived, spec_json, spec_hash unique; trigger blocks
spec/kind update after draft); jobs(id, experiment, resource, status
queued|running|succeeded|failed|cancelled|abandoned, idempotency_key unique, pid, out_dir, times,
error; partial unique index (resource) WHERE running); bundles(hash pk, experiment, spec_hash must
match, class primary|exploratory, manifest_json); cells(pk bundle,block,cell; unique
experiment,block,cell); requests; engine_snapshots; eval_trials(pk bundle,arm,task,trial; attempt,
seed, run_id, status, scored, passed_strict, passed_normalized, grader_version, tags, final_text);
analyses(unique experiment, inputs_hash, analysis_version; derived).
Restart: live job PID -> reattach; dead -> `abandoned`; complete bundle -> auto-import.

## Keep
Recorder/replay contract (byte-identical replay, `Retry-After` semantics), fault injection, tenant
auth, registry, observability, pass@k/bootstrap/gate math, agent loop structure.

## Not building
Multi-user, Postgres, broker, k8s, KV-event routing, prefix replication, autoscaling, mid-block resume.

## Phases
- S0 GPU smoke (Kaggle T4x2): each GPU serves vLLM 0.26; block override visible in
  `cache_config_info`; reset zeroes reuse; `ignore_eos` passes gateway; hit-counter delta matches probe.
- S1 gateway/router fixes (decision 6), `tokens_per_s` streaming fix, benchmark CLI import crash,
  CI entrypoint smoke.
- S2 bundle, runner, load generator; tested against stub workers + fake `/metrics`. Accept: stub
  A/A within +-5%; crash leaves no COMPLETE; checksums verify; busy port caught.
- S3 Lab core: schema, freeze, import, routing analysis, API. Accept: re-import no-op; spec mismatch
  422; duplicate block 409; synthetic 30% effect CONFIRMED; pure A/A INCONCLUSIVE.
- S4 UI v1: experiments, editor/freeze, import, results/validity, live gateway. No key in any URL.
- S5 routing experiment: calibration spec then main spec, >=5 blocks, run notebook.
- S6 eval track: decisions 8 and 9, eval bundle, eval + inspector pages, `repeat_runs_differ` fix
  (compare response text); then model runs (Qwen2.5 3B local, 7B T4).
- S7 docs: mark Phase 5/7/8 superseded; update CLAIMS from verdicts only.

Proposed (NOT approved) main prediction: uniform workload, 0.7x capacity, 1.5x KV pressure, gated
prefix-aware improves p95 TTFT over round robin by >=15%. The user decides before freeze.
