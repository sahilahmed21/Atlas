# Atlas core issues: verified research (2026-12-22)

Input for the architecture redesign. Every finding below was reproduced on current master
(`da8167c`) or read from a primary artifact (code, CSV, Colab log). Nothing here is inferred from
docs alone.

## 1. The root cause

Atlas was built as a system first, and evidence was collected afterwards. No phase started from a
falsifiable claim with a setup that could fail. The result:

- The routing headline (sticky is ~2x slower) is an algebraic property of the simulator.
- The `pass^k` headline is the Bernoulli rate typed into the scripted model.
- The only real-GPU routing runs could not have shown a cache effect, and their environment was not
  controlled.

The engineering is careful (claims table, replay contract, calibration study). The gap is
experimental design, not code quality.

## 2. Routing: what the evidence actually measures

### 2.1 The simulator decides the winner by construction

`benchmarks/fake_worker.py`: `ttft = base + 25 ms * (cumulative requests this worker has served)`.
The pressure term never decays and is not queue depth. It counts lifetime requests.

- Sticky puts n requests on one worker and round robin puts n/2 on each. The p50 ratio is therefore
  about n/(n/2) = 2. Simulator output matches the closed form exactly at n = 24, 48 and 96
  (147.5 vs 297.5 ms at n = 24).
- Sweep: miss cost {20, 100, 1000, 10000} ms x queue penalty {0, 1, 5, 25, 100} ms x 4 patterns =
  80 cells. Prefix-aware wins **0** on p50 (16 ties, 64 losses). It wins p95 only when a miss costs
  10 s.

Conclusion: the Phase 5 "2x" result is the latency formula, not a finding.

### 2.2 "Cache hit %" is the router's own label, not a cache measurement

`cache_hit_pct` counts the `x-atlas-cache-signal: hit` header the router itself sets. Round robin
never sets it, so it always reports 0%.

| Pattern | Strategy | Reported hit % | True hit % in simulator's warm set |
| --- | --- | ---: | ---: |
| high_reuse | round_robin | 0.0 | 91.67 |
| high_reuse | prefix_aware | 95.83 | 95.83 |
| high_reuse | prefix_aware, margin 1 | 45.83 | 91.67 |

On the real GPU, vLLM's own log for worker-b after the round-robin cell shows
`Prefix cache hit rate: 44.2%`, while Atlas reported 0%. Atlas never reads
`vllm:prefix_cache_hits` / `vllm:prefix_cache_queries` or per-response cached-token counts.

### 2.3 The live prompts had almost nothing to cache

Tokenized with the repo's Qwen2.5 tokenizer (`models/Qwen2.5-0.5B-Instruct/tokenizer.json`):

- Each request is 30-31 tokens. Requests share 24 tokens, which is **one** full 16-token KV block.
- Maximum saving from any routing policy: 16 tokens of prefill per request.
- A block-level replay of the exact request sequence reproduces vLLM's 44.2% on worker-b, so the
  model of what was cached is correct.
- Round robin has the shared block on both replicas after 2 requests. From then on, sticky and
  round robin get identical cache hits.

### 2.4 The Colab environment was not controlled

From the exported Colab notebook of the 2026-08-12 session:

- Cells ran out of order (execution counts 42-45 ran before 46-52). The matrix run (exec 45)
  predates the cells that launched and inspected the servers.
- At exec 52, `ss` shows ports 8001/8002 held by pids 2131/2143. The launches shown in the
  notebook are pids 3213 (8001) and 5432 (8002). 5432 died with
  `OSError: [Errno 98] Address already in use`. The servers that answered were launched in cells
  that are not in the export, so their config is unrecorded.
- A logged engine on the same T4 got `Available KV cache memory: 0.25 GiB` /
  `GPU KV cache size: 22,192 tokens`, with 4.38 GiB counted as "non-torch memory": other engines
  were holding the GPU. At least three vLLM engines shared one T4.
- `tokens_per_s_mean` is 0.0 in every live row: the metric is broken in streaming mode.

### 2.5 Live results are two single runs with opposite signs

| Run | round_robin p50 | prefix_aware p50 | Sticky vs RR |
| --- | ---: | ---: | ---: |
| `results/phase5-live/routing_matrix_live.csv` | 28.557 ms | 33.320 ms | +17% |
| `results/phase8/gate_matrix_live.csv` | 35.857 ms | 26.441 ms | -26% |

Harness noise floor (A/A test: two identical 20 ms stub servers, no cache, 16 runs in both
strategy orders): sticky vs RR p50 ranged **-1.8% to +3.3%**. The live swings are 5-8x that, so
they come from the GPU side (shared T4, co-resident engines, warm state, run order), not from the
harness. With one run per cell and no controls they cannot be attributed to routing.

### 2.6 Routing code defects

- **Tie-break always picks `worker-a`.** `_least_load_worker` sorts by `(load, id)`. Sequential
  traffic has load 0 at every decision. With 16 different prefixes x 12 rounds, margin 0 placed
  all 192 requests on worker-a.
- **`create_app(loads={})` drops the caller's dict.** `app.state.loads = loads or {}` replaces an
  empty dict with a new one, so the simulator's `loads` view is not the gateway's. A non-empty dict
  is shared. Harmless in sequential runs, wrong under concurrency.
- **The load gate's "load" is decaying served count, not queue depth**, when margin > 0
  (`_route_loads`, `SERVED_WINDOW_S`). Under sequential traffic it behaves like round robin.

### 2.7 The benchmark harness cannot run as documented

- `python benchmarks/run_routing_matrix.py ...` on master fails with
  `ModuleNotFoundError: No module named 'recorder'`. The script's `sys.path` list lacks
  `platform/recorder`, which the gateway now imports. Tests pass only because pytest's
  `pythonpath` includes it. CI runs `evals/demo.py`, not this CLI.
- Live mode uses `TestClient(app)` without `with`. Each request runs on a fresh event loop while the
  httpx worker pool is reused across loops. On Windows this crashes after the first request
  (`RuntimeError: Event loop is closed`). On Colab it produced `ValueError: <Token ...> was created
  in a different Context` tracebacks. It also forces a new TCP connection per request.
- The harness is a sequential `for` loop over the trace, so it **cannot create concurrency or
  queueing**. The trade-off sticky routing is about (cache reuse vs one overloaded replica) needs
  both.

## 3. Evals: what the evidence actually measures

### 3.1 `pass^k` is an input

| Scripted q | pass@1 | pass^6 | q^6 |
| ---: | ---: | ---: | ---: |
| 0.5 | 0.539 | 0.026 | 0.016 |
| 0.8 | 0.841 | 0.339 | 0.262 |
| 0.95 | 0.977 | 0.881 | 0.735 |

(32 tasks x 12 trials, seed 11.) The metric recovers the configured rate. The agent also sends
`temperature: 0`, so repeat trials on a real model are close to copies. The Noise Floor Audit
paper measures 0.7-2.7% ever-flip at temperature 0 on BFCL. `pass^k` then measures decoder
determinism, not agent reliability.

### 3.2 Pipeline defects (all reproduced)

- **One client timeout aborts the eval.** Injected `httpx.ReadTimeout` at request 20: 8/96 trials
  saved. At request 100: 48/96. `runner.py` gathers without `return_exceptions`.
- **The gate crashes when a trial is missing.** One provider error leaves n=5 < k=6:
  `ValueError: need 1 <= k <= n and 0 <= c <= n (got n=5, c=5, k=6)`.
- **Gateway throttling is scored as agent failure.** One `rate_limited` trial out of 24 moves
  pass^6 to 0.75.
- **The grader rejects most correct real-model phrasings.** Rejected: `**ANSWER: 42**`,
  `ANSWER: **42**`, `ANSWER: 42 customers`, `The answer is 42.`, `ANSWER: 1234.5 USD`,
  `ANSWER: North region`, `ANSWER: 'north'`, `ANSWER: **North**`. Accepted: `ANSWER: 42`,
  `ANSWER: $1,234.50`, `ANSWER: north`. The paper "When the Gain Is in the Ruler" reports a 32%
  score swing from grader strictness alone.
- **`repeat_runs_differ` is always true.** The request body carries `"user": run_id`, and the run
  id includes the trial number, so request hashes always differ. With a deterministic model at
  q=1.0 every task reported `True`.

### 3.3 The task set is small and repetitive

32 tasks, **14** distinct SQL shapes. The 16 tasks the demo and gate use have **6** shapes
(4 x `customers_in_*`, 4 x `avg_paid_*`, ...). Gate power at that size is 50.3% for a 0.8 -> 0.5
drop (from `results/gate-calibration/`).

### 3.4 The only real-model run

`results/real/spike.json`: Gemini free tier, 3 tasks x 2 trials = 6 runs. 3 answered,
3 `provider_error` (rate limits). `docs/RESULTS.md` says 8 trials and 5 errors; the data says 6
and 3.

## 4. What the literature says the experiment needs

- **Preble (ICLR 2025)**: prefix-aware placement pays off when many prefixes compete for
  limited KV across GPUs. A hot prefix must be replicated or it overloads one GPU. Gains reported
  under concurrent load on real workloads.
- **SGLang router**: cache-aware routing while balanced, shortest-queue when
  `max-min > abs_threshold` and `max > rel_threshold * min`. Load means queued or running requests.
- **llm-d precise prefix-cache routing**: the router subscribes to the engine's KV cache events.
  The engine is the source of truth for cache state, not a router-side guess.
- **tau-bench / ThinkingBox / Beyond pass@1**: `pass^k` is meaningful with sampled trials on a
  real model over distinct tasks. ThinkingBox reports Claude Opus 5 at 66.5% pass@1 vs 47.5% pass^20.
- **Noise Floor Audit**: prompt perturbation variance is 11-58x rerun variance at temperature 0.
  Rerun-only reliability understates the noise floor.

Atlas is missing each of these preconditions: concurrency, prefixes that overflow one replica's KV,
engine-side cache measurement, sampled trials on a real model, and a robust grader.

## 5. Preconditions for a valid experiment (input to the design)

Routing:
1. Two replicas on two GPUs (not time-sliced on one T4), each launched fresh per cell, with
   `vllm` launch args and KV size recorded in the CSV.
2. Prefixes long enough to matter and numerous enough to overflow one replica's KV
   (e.g. 16 x ~1,800 tokens against ~22k tokens of KV), plus a hot-prefix workload.
3. Concurrent open-loop load at several arrival rates, so queues form.
4. Engine counters (`vllm:prefix_cache_hits`, `vllm:prefix_cache_queries`) scraped per cell.
5. At least 5 runs per cell, randomized strategy order, A/A baseline, prediction written first.
6. Fix the tie-break, the `loads` dict, the harness event loop and the CLI import first.

Evals:
1. A real model with sampled trials (temperature > 0, seed per trial).
2. Timeout-tolerant runner; provider and gateway errors excluded from scoring, not counted as
   failures; gate handles n < k.
3. A grader validated on real outputs, and more distinct task shapes.
4. 12+ trials per task for the gate to have usable power.
