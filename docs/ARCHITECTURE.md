# Architecture

Atlas is two systems sharing one gateway:

1. A **multi-tenant OpenAI-compatible serving substrate**: auth, rate limits, routing, metrics, traces, and a live request feed.
2. An **agent flight recorder and eval harness**: capture each model call, replay it without the upstream, inject deterministic faults, and measure agent reliability.

The recorder sits on the call path, so it works for any agent that can send an `x-atlas-*` header. It is not tied to a particular framework.

## Request flow

```text
client
  |
  v
FastAPI / middleware
  |-- bearer auth (constant-time key compare, tenant lookup)
  |-- 1 MiB request body limit
  |-- model allowlist for the tenant
  |-- record / replay / live mode dispatch
  |-- RPM admission (process-local, bounded)
  |-- router selection (round-robin / least-load / prefix-aware)
  |-- upstream OpenAI-compatible worker
  |-- response capture, token/timing accounting, metrics, events, OTel span
  v
client
```

A request in `live` mode never touches the recorder. A request with `x-atlas-mode: record` or `replay` enters the recorder path.

### Recorder contract

| Header | Meaning |
| --- | --- |
| `x-atlas-mode: record` | Call the upstream, persist the step, then return its bytes |
| `x-atlas-mode: replay` | Never call the upstream; return the stored bytes or fail closed |
| `x-atlas-run-id` | Stable run identifier, scoped to the authenticated tenant |
| `x-atlas-step` | Monotonic step index within the run |
| `x-atlas-fault-seed`, `x-atlas-fault-rate` | Deterministic fault injection in record mode |

Replay is fail-closed:

- Unknown run or step: `404 replay_step_missing`.
- Changed request body at a known step: `409 replay_divergence`, with the first differing step in the payload.
- Recorder unavailable or schema mismatch: `503 recorder_unavailable`.

Faults are a pure function of `(seed, step, rate)`, not a call counter, so rerunning the same trial reproduces the same fault. The applied fault name is stored with the step, so replay does not need the seed.

## Components

| Component | Location | Responsibility |
| --- | --- | --- |
| Gateway app | `platform/gateway/app.py` | HTTP surface, auth, body limits, error envelopes, mode dispatch, bounded in-memory state, recording orchestration |
| Recording service | `platform/recorder/recording.py` | Record, replay, divergence, fault selection, run closure |
| Tenants | `platform/tenant/tenants.py` | Frozen tenant records; YAML loading; `admin` scope |
| RPM limiter | `platform/tenant/rpm.py` | Process-local sliding-window limits with bounded memory |
| Router | `platform/router/strategies.py` | Round-robin, least-load, prefix-aware selection |
| Recorder | `platform/recorder/recorder.py` | SQLite WAL storage, migrations, replay/fault helpers, retention |
| Metrics | `platform/observability/atlas_metrics.py` | Prometheus counters/histograms/gauges with internal counters |
| Events | `platform/observability/request_events.py` | Bounded request event ring for SSE |
| Tracing | `platform/observability/otel_hooks.py` | Optional OTLP spans, GenAI attributes, traceparent extraction, shutdown |
| Worker client | `workers/openai_worker_client.py` | Async OpenAI-compatible HTTP client with timeouts |
| Worker registry | `platform/registry/workers_registry.py` | YAML-backed worker endpoints |
| Evals | `evals/` | SQL tasks, scripted + provider models, `pass@k`/`pass^k`, gate, demo |
| Benchmarks | `benchmarks/` | Recorder overhead, routing matrix, load demo |

## Recorder storage

SQLite in WAL mode, one writer thread per gateway process.

```sql
CREATE TABLE runs (
    tenant_id    TEXT NOT NULL,
    run_id       TEXT NOT NULL,
    created_at   REAL NOT NULL,
    status       TEXT NOT NULL,      -- open | closed | incomplete
    PRIMARY KEY (tenant_id, run_id)
);

CREATE TABLE steps (
    tenant_id         TEXT NOT NULL,
    run_id            TEXT NOT NULL,
    step              INTEGER NOT NULL,
    req_hash          TEXT NOT NULL,
    req_body          BLOB NOT NULL,
    resp_status       INTEGER,
    resp_body         BLOB,
    is_stream         INTEGER NOT NULL DEFAULT 0,
    worker_id         TEXT,
    ttft_ms           REAL,
    completion_ms     REAL,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    fault             TEXT,
    outcome           TEXT,
    ts                REAL NOT NULL,
    PRIMARY KEY (tenant_id, run_id, step),
    FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, run_id) ON DELETE CASCADE
);
```

- The primary key makes writes idempotent: the same step can be rewritten, not duplicated.
- The request hash detects semantic divergence even when JSON field order changes.
- `PRAGMA user_version` drives migrations. Version 2 adds the step index for ordered pagination.
- `get_run` is paginated with `limit`, `after_step`, `has_more`, and `next_step`; `limit=0` returns no steps.
- Missing steps are failures, not silently skipped.

## Concurrency and lifecycle

- The gateway is async. SQLite work goes through a single writer thread; reads use short-lived connections.
- Recorder `mark_incomplete` and `close` are non-blocking from the request path. Shutdown drains the queue with a bounded timeout.
- RPM state is process-local, guarded by a lock, bounded by tenant count and window length. It is correct for one process, not for a fleet.
- Prefix ownership and served counts are process-local and bounded. They reset on restart.
- Run closure is enforced in `try/finally` in the eval runner: a crashed trial cannot leave a run silently `open`.
- OTel export is optional. The tracer provider is shut down on app shutdown; tests that create `TestClient` without a context manager do not depend on it.

## Security posture

- Tenant lookup uses constant-time key comparison.
- Tenant IDs never come from the request body; they come from the authenticated key.
- `/metrics` requires an admin tenant.
- Request bodies are capped at 1 MiB; malformed JSON is rejected before routing.
- `/atlas/runs/*` is tenant-scoped; one tenant cannot read another tenant's runs.
- Demo keys in `configs/tenants/example.yaml` are synthetic and documented as such.
- The recorder stores prompts and responses. Treat the database as sensitive.

## Deployment topologies

**Local demo.** One gateway process, one SQLite file, optional fake or local vLLM workers.

**Single-node observability.** Gateway plus Prometheus, Grafana, and Postgres via `docker-compose.yml`. The gateway remains the only writer to its recorder file.

**Not supported.** Multiple gateway replicas sharing one recorder file; distributed RPM; global prefix ownership; RDMA or multi-node disaggregation. Those are design directions, not implemented behavior. See [LIMITS.md](LIMITS.md).

## Design tradeoffs

- **SQLite over Postgres for the recorder.** Zero-ops, exactly what a single-node demo and a paper reproduction need. It cannot be a shared multi-writer store.
- **Fail-closed replay.** A missing or divergent step is an error. Silent live fallback would make a "replay" run meaningless.
- **Deterministic faults over random mocks.** A seed and step fully determine the fault, so failures are reproducible in CI and in a paper.
- **Process-local state.** It keeps the gateway dependency-free and honest. The docs say exactly where it stops scaling.
- **Curated docs with retained phase evidence.** The repo keeps architecture, claims, results, limits, and a runbook alongside phase notes and reproducible result artifacts. The curated docs state the supported claims; phase notes preserve the reasoning and findings behind recent changes.

## Related documents

- [Agent recorder contract](AGENT_RECORDER.md)
- [Claims and evidence](CLAIMS.md)
- [Results](RESULTS.md)
- [Limits](LIMITS.md)
- [Runbook](RUNBOOK.md)
