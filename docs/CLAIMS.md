# Claims and evidence

This page keeps the project honest. Every allowed claim names its artifact and its boundary. If a claim is not in this table, do not make it.

## Allowed claims

| Claim | Evidence | Boundary |
| --- | --- | --- |
| Byte-identical replay with zero upstream calls | `evals/demo.py` replays 96/96 trials; `platform/recorder/test_recorder.py` asserts exact response bytes; `evals/test_replay_after_gateway_refusal.py` replays runs that were throttled or hit a recorder failure while recording | Gateway output only. An agent's final answer is identical only if the agent is deterministic given those bytes. Gateway refusals carry `Retry-After`, and client timeouts and connection failures are resent, all at the same step |
| Idempotent, tenant-scoped run storage | SQLite WAL; `(tenant, run, step)` primary key; canonical request hash; 50-concurrent-run test | One writer thread and one gateway replica per SQLite file |
| Deterministic fault injection | `fault_for(seed, step, rate)` is pure; applied faults are stored in the step row | Five synthetic failures. No wall-clock latency fault |
| `pass@k` and `pass^k` with task-level bootstrap CIs | `evals/` and `evals/test_eval_pipeline.py` | Computed on the bundled SQL benchmark with a scripted model, not a real LLM |
| Paired regression gate | `evals/` gate compares baseline and candidate per task, then bootstrap CIs | Offline scripted scenario; not calibrated against real-model variance |
| Gate false-positive rate is 1.7-3.8% (nominal 2.5%) on synthetic outcomes | `python evals/gate_study.py 1000 12`; `results/gate-calibration/gate_calibration.csv` (1000 pairs per cell) | ScriptedModel's Bernoulli rule plus one synthetic heterogeneous generator, q=0.8, k=6. Not real-model variance |
| At the demo's size (16 tasks x 6 trials) the gate catches a 0.8 -> 0.5 drop 50.3% of the time; 16 x 12 catches it 99.8% | same artifact | Synthetic, uniform task difficulty, k=6 |
| Recorder overhead is below this benchmark's resolution at 1 run and grows with concurrency | `benchmarks/recorder_overhead.py`; `results/real/group_commit.json` (after group commit): added p50 0.652 ms at 1 concurrent run with a **negative** added p95 (-1.189 ms), i.e. inside the noise; **76.7 ms** p50 at 50; group commit reduced 200 writes at 50 runs to 4 transactions without moving p50 | Single machine, in-process ASGI, instant fake upstream, 3 steps x 5 repeats. The cost is per-request event-loop CPU, not SQLite commit |
| Phase 1: naive Hugging Face generation works for short prompts on a 4 GB laptop GPU | `results/phase1/naive_load.csv`: Qwen2.5-0.5B, 23 prompt / 32 new tokens, 19.15 tok/s at 1 stream, 3.46 tok/s at 8; latency cliff >5x at 8 | RTX 3050 Laptop, one model, one prompt shape, one run. Not a throughput win |
| Phase 3: vLLM is the practical baseline on a T4 | `results/phase3/vllm_load.csv`: 120.3 tok/s at 1, 152.1 at 2, 148.4 at 4, 139.9 at 8; all rows `status=ok` | Colab T4, one model, 23 prompt / 32 new tokens, batch-wall TTFT proxy |
| Phase 2 simulations show allocator, scheduler, and prefix-cache effects | `results/phase2/*.csv` from `fundamentals/` toy simulators | CPU simulations, not GPU measurements |
| Provider connectivity spike exposes 429 fragility | `results/real/spike.json`: 6 trials (3 tasks x 2), 3 passed, 3 `provider_error`, 39 requests, 27 errors | Free-tier Gemini, one run, rate-limited. **Not** an eval result |
| An eval survives a client timeout or one broken trial; infrastructure outcomes are not scored | `evals/test_infra_outcomes.py` | Injected failures on the scripted model; not observed against a real provider |
| Atlas Lab freezes a spec before evidence is imported and computes the verdict from raw rows | `lab/test_api.py`, `lab/test_eval.py` | Exercised on synthetic and stub bundles only. No experiment has a verdict. The freeze check trusts the run time the bundle itself reports |
| Recordings of real hosted models replay byte-identically with zero model calls | `evals/replay_bundle.py` on `results/real-pilot/bundle/recorder.db`: 800/800; `evals/test_replay_bundle.py` | Two Gemini flash-lite models, one pilot; no streaming; 209 of the steps are recorded upstream errors |
| Real-model pilot: 288/288 trials passed, so the SQL tasks are too easy to compare these models | `results/real-pilot/bundle/eval_trials.jsonl` | Exploratory bundle, no verdict, 12 tasks |
| The project has a tested offline Python codebase | `python -m pytest platform workers benchmarks evals lab -q`; CI runs the offline suite | GPU experiments under `fundamentals/` are separate |

## Superseded results

No routing latency or cache-hit claim is currently supported. The Phase 5 simulation, the Phase 7
live run and the Phase 8 gate runs are superseded
([why](../notes/core-issues-research.md#2-routing-what-the-evidence-actually-measures)):

| Artifact | Why it supports nothing |
| --- | --- |
| `results/phase5/routing_matrix.csv` | The simulator's latency is a formula of requests served per worker, so the ~2x gap follows from the placement rule |
| `results/phase5-live/routing_matrix_live.csv` | Prompts shared one KV block, replicas shared one uncontrolled T4, one run per cell; "cache hit %" is the router's own label |
| `results/phase8/gate_matrix.csv`, `gate_matrix_live.csv` | Same setup as above; the gate used served counts, not queue depth |

A new routing claim needs a Lab verdict (`CONFIRMED` or `REFUTED`) on a `primary` bundle.

## Forbidden claims

| Do not say | Why |
| --- | --- |
| "Production-ready multi-tenant platform" | No HA, no shared state, no multi-replica recorder, no hardening beyond demo scope |
| "The eval or the gate is validated on a real model" | The SQL pilot saturated at 100% and the tau-bench pilot is incomplete |
| "DistServe / RDMA / multi-node implemented" | No. Those appear only as design directions |
| "Kubernetes / KEDA autoscaling implemented" | No. Manifests are planning sketches or absent |
| "Prefix-aware routing improves (or worsens) latency" | No valid experiment has run |
| "10/10 at 32 concurrent streams" or "171.81 tok/s decode" | These figures are not in the current artifacts and must not be repeated |
| "Survives arbitrary agent crashes with a complete run" | Run closure is best-effort in `finally`; a hard process kill can leave a run open |
| "The gate reliably catches regressions" at demo size | Power is 50.3% for the demo's own drop at 16 x 6 |
| "Recorder overhead is negligible at all concurrency" or "0.7 ms overhead" | It grows with concurrency, and at 1 run the benchmark cannot resolve it (negative p95). Quote the measured condition |
| "Semantic / LLM-judge grading" | No judge and no hand-labeled failure taxonomy |
| "Enterprise security" | Demo keys, no secret manager, no audit log, no per-tenant encryption |
| "RPM is cluster-wide" | Process-local only |

## Evidence map

| Artifact | What it proves |
| --- | --- |
| `results/phase1/naive_load.csv` | Naive HF baseline and latency cliff on the laptop GPU |
| `results/phase2/*.csv` | CPU simulations for allocator, scheduler, prefix cache |
| `results/phase3/vllm_load.csv` | vLLM baseline on T4 |
| `results/phase5*`, `results/phase8` | Superseded, see above |
| `results/real/group_commit.json` | Recorder overhead and group-commit effect |
| `results/real/spike.json` | Provider connectivity spike, not an eval |
| `evals/demo.py` | End-to-end record/replay/fault/gate demonstration |

## How to update this page

1. Add the claim only after the artifact exists and can be rerun.
2. State the method, sample size, and boundary in the same row.
3. If a number is a single run or a simulation, say so in the claim itself.
4. Remove or move a claim to forbidden when its evidence is superseded.

See [RESULTS.md](RESULTS.md) for tables and [LIMITS.md](LIMITS.md) for what is not implemented.
