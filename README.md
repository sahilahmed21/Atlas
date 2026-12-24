# Atlas

**An OpenAI-compatible LLM gateway that records agent runs, replays them byte-for-byte, injects seeded faults, and measures agent reliability with `pass^k`.**

Atlas sits on the LLM call path, so every model call an agent makes can be captured, replayed without the model, and perturbed reproducibly. Underneath is the multi-tenant serving substrate the project started as: routing, rate limits, metrics, and a live request feed.

[Agent recorder](docs/AGENT_RECORDER.md) · [Architecture](docs/ARCHITECTURE.md) · [Results](docs/RESULTS.md) · [Claims](docs/CLAIMS.md) · [Limits](docs/LIMITS.md) · [Runbook](docs/RUNBOOK.md)

---

## Try it

No API key and no GPU required. The demo uses a deterministic scripted model, so it proves the machinery, not a real LLM's quality:

```powershell
pip install -r requirements-gateway.txt
python evals/demo.py
```

It runs 16 SQL-agent tasks x 6 trials through the gateway in **record** mode, replays all 96 trials with the upstream forbidden, then shows the regression gate failing a degraded candidate and bisecting the first differing step. That catch is one draw: at this size (16 tasks x 6 trials) the gate catches the demo's 0.8 -> 0.5 drop only 50.3% of the time ([gate calibration](results/gate-calibration/README.md)).

Run the gateway locally:

```powershell
python atlas_cli.py gateway
```

Then:

```powershell
curl http://127.0.0.1:8080/v1/models -H "Authorization: Bearer sk-atlas-demo-key"
```

The default worker config points at two OpenAI-compatible vLLM servers on ports 8001/8002. Without them, `/v1/models` and the recorder still work; chat requests return a clean `502 upstream_error`.

Docker is available for the gateway plus observability stack:

```powershell
docker compose up --build
```

---

## What is actually established

| Claim | Evidence | Boundary |
| --- | --- | --- |
| Byte-identical replay with zero model calls | 96/96 replayed trials in `evals/demo.py`; recorder tests assert exact response bytes | Gateway output only; an agent's answer is identical only if the agent is deterministic given those bytes |
| Idempotent, tenant-scoped run storage | SQLite WAL, `(tenant, run, step)` primary key, canonical request hash, 50 concurrent runs test | One writer thread and one gateway replica per file |
| Deterministic fault injection | `fault_for(seed, step, rate)` is a pure function; applied faults are recorded | Synthetic faults only; no wall-clock latency fault |
| `pass@k` / `pass^k` with task-level bootstrap CIs and a paired gate | `evals/` + `evals/test_eval_pipeline.py` | Offline `ScriptedModel` results; **not** a real-model eval |
| Real-model recordings replay byte-identically | 800/800 recorded steps from two Gemini models, 0 model calls: `python evals/replay_bundle.py results/real-pilot/bundle/recorder.db` ([pilot](results/real-pilot/README.md)) | No streaming responses in that set; 209 of the 800 are recorded upstream errors |
| Recorder overhead is small at low concurrency | In-process ASGI benchmark with an instant fake upstream: below the benchmark's resolution at 1 run (added p95 is negative), +76.7 ms p50 at 50 concurrent runs | Single machine, no network or real model, 3 steps x 5 repeats; quote the method, not one point estimate |
| Serving baselines | Phase 1 RTX 3050, Phase 3 Colab T4 | One run per cell. The Phase 5/7/8 routing results are [superseded](docs/CLAIMS.md#superseded-results) |

See [docs/RESULTS.md](docs/RESULTS.md) for every number and [docs/CLAIMS.md](docs/CLAIMS.md) for what must not be claimed.

## Current project status

The current focus is the agent recorder and its offline reliability-evaluation workflow. Phase 1
correctness work is complete: gateway refusals can be retried at the same recording step, the
provider spike has a hard request cap that preserves completed results, and the paired gate has a
synthetic calibration study. The calibration estimates 1.7–3.8% false positives against a nominal
2.5%; at the demo's 16 tasks x 6 trials, power to catch the tested 0.8 -> 0.5 regression is 50.3%.
These are synthetic results, not real-model validation.

[Atlas Lab](lab/README.md) runs preregistered routing and eval experiments and computes verdicts from
raw evidence. A first [real-model pilot](results/real-pilot/README.md) passed 288/288 trials on two
Gemini models, so its SQL tasks are too easy to test the gate. A
[tau-bench pilot](results/tau-bench-pilot/README.md) is incomplete (free-tier quota). No experiment
has a verdict, and no valid routing experiment has been run.

## Architecture at a glance

```text
Agent / OpenAI-compatible client
             |
             v
      FastAPI gateway
  auth -> limits -> tenant model allowlist
             |
       live / record / replay
        /             \
       v               v
 router + workers   SQLite flight recorder
       |               |
       +--- metrics, traces, request events
                       |
             eval runner / replay / gate
```

The recorder is integrated into the gateway request path. In record mode it stores the canonical
request hash and response bytes for each tenant-scoped run step. Replay checks the request and
returns the stored gateway response without calling a worker. The eval harness uses this contract
to capture tool-calling agent trials, replay them offline, and compare paired baseline and candidate
results. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
[docs/AGENT_RECORDER.md](docs/AGENT_RECORDER.md) for component and API details.

### What is not established

- No conclusive real-model `pass^k` eval. The SQL pilot saturated at 100% and the tau-bench pilot is incomplete.
- No LLM judge or hand-labeled failure taxonomy. Gate calibration exists only on synthetic outcomes ([results/gate-calibration](results/gate-calibration/README.md)), not real-model variance.
- No multi-node, RDMA, DistServe, or Kubernetes deployment. KEDA files are planning sketches.
- RPM, in-flight loads, prefix ownership, event streams, and the recorder are process-local.

---

## Architecture

```text
Client / agent
     |
     v
+--------------------------------------------------------------+
| FastAPI gateway (platform/gateway)                           |
| auth -> body limit -> model allowlist -> record/replay/fault |
|      -> RPM -> router -> upstream worker -> metrics/traces   |
+-------------------+----------------------+-------------------+
                    |                      |
                    v                      v
          SQLite flight recorder     OpenAI-compatible workers
          (platform/recorder)        (workers/)
                    |
                    v
          Prometheus + OTel + SSE event ring
```

The recorder is the center of the current version:

- **Record:** `x-atlas-mode: record`, `x-atlas-run-id`, `x-atlas-step`. One immutable row per step holds the request hash, exact response bytes, status, tokens, and timings.
- **Replay:** `x-atlas-mode: replay` fails closed. A missing step is `404`; a changed request is `409 replay_divergence` naming the first differing step.
- **Faults:** `x-atlas-fault-seed` / `x-atlas-fault-rate` inject one of five deterministic failures. Applied faults are stored, so replay needs no seed.
- **Evals:** `evals/` runs a tool-gated SQL agent, grades outcomes, computes `pass@1` vs `pass^k`, and compares a candidate with a paired regression gate. Gateway refusals (`429` throttle, `503` recorder busy) carry `Retry-After` and are resent at the same step, so a throttled recording still replays; zero-tool answers fail as `no_tool`.

The gateway also exposes `/v1/models`, tenant-scoped `/atlas/snapshot` and `/atlas/events`, `/atlas/runs/*`, `/metrics` (admin tenants only), `/healthz`, and the static dashboard at `/dashboard/`.

---

## Repository layout

```text
platform/
  gateway/        FastAPI app, HTTP helpers, routing state, recording service
  tenant/         YAML tenants, constant-time auth, bounded process-local RPM
  router/         round-robin, least-load, prefix-aware strategies + bounded owner map
  recorder/       SQLite WAL recorder, replay/fault helpers, retention CLI
  observability/  Prometheus metrics, request event ring, OTel hooks
  registry/       worker registry
workers/          async OpenAI-compatible HTTP client
evals/            SQL tasks, reference agent, pass^k stats, regression gate, demo
benchmarks/       recorder overhead, routing matrix, load demo
dashboard/        static live request feed
configs/          demo tenants and worker registry
docs/             curated architecture, claims, results, limits, runbook
results/          measured artifacts (CSV, JSON, charts, write-ups)
```

---

## Development

```powershell
python -m pytest platform workers benchmarks evals lab -q
uvx ruff check .
python evals/demo.py
```

The dev setup uses system Python 3.12.10 (CI uses 3.12). The test suite is offline and uses fakes for workers and providers. CI installs only the gateway/worker/benchmark dependencies; the GPU experiments under `fundamentals/` are separate.

See [docs/RUNBOOK.md](docs/RUNBOOK.md) for environment variables, the recorder database, observability, and real-provider spike commands.

---

## License

MIT. The demo API keys in `configs/` are synthetic (`sk-atlas-demo-key`, `sk-atlas-other-key`); do not reuse them outside local demos.
