# Runbook

## Prerequisites

- Python 3.12 (dev setup: system Python 3.12.10; CI: 3.12)
- uv (recommended) or pip
- Optional: Docker Desktop for the observability stack
- Optional: two OpenAI-compatible workers on `127.0.0.1:8001` and `:8002` for live routing

## Setup

```powershell
uv sync --group dev
Copy-Item .env.example .env
```

The demo keys are synthetic:

| Tenant | Key | Notes |
| --- | --- | --- |
| `demo` | `sk-atlas-demo-key` | Normal tenant |
| `other` | `sk-atlas-other-key` | Isolation demos |
| `ops` | `sk-atlas-ops-key` | Admin tenant; required for `/metrics` |

Do not reuse these keys outside a local demo.

## Gateway

```powershell
python atlas_cli.py gateway
```

Equivalent without the CLI:

```powershell
uv run uvicorn platform.gateway.app:create_app_from_env --factory --port 8080
```

Useful environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `ATLAS_TENANTS` | `configs/tenants/example.yaml` | Tenant YAML |
| `ATLAS_WORKERS` | `configs/models/workers.yaml` | Worker registry YAML |
| `ATLAS_STRATEGY` | `round_robin` | `round_robin`, `least_load`, or `prefix_aware` |
| `ATLAS_PREFIX_LOAD_MARGIN` | `0` | `0` disables the prefix load gate; `1` enables it |
| `ATLAS_RECORDER_DB` | unset | Enables the recorder at this SQLite path |
| `ATLAS_RECORD_MAX_BYTES` | `8388608` | Max recorded response bytes |
| `ATLAS_ALLOW_QUERY_KEY` | unset | `1` allows `?api_key=` for the dashboard EventSource |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Enables OTLP/HTTP tracing |
| `ATLAS_OTEL_CONSOLE` | unset | `1` prints spans to stdout |

Checks:

```powershell
curl http://127.0.0.1:8080/healthz
curl http://127.0.0.1:8080/v1/models -H "Authorization: Bearer sk-atlas-demo-key"
curl http://127.0.0.1:8080/metrics -H "Authorization: Bearer sk-atlas-ops-key"
```

The dashboard is at `http://127.0.0.1:8080/dashboard/`.

## Recorder

```powershell
$env:ATLAS_RECORDER_DB = "atlas_runs.db"
python atlas_cli.py gateway
```

Inspect a run:

```powershell
curl "http://127.0.0.1:8080/atlas/runs/my-run?limit=20&after_step=0" `
  -H "Authorization: Bearer sk-atlas-demo-key"
```

The response contains `steps`, `has_more`, and `next_step`. `limit=0` returns no steps. Replay a run with:

```powershell
curl http://127.0.0.1:8080/v1/chat/completions `
  -H "Authorization: Bearer sk-atlas-demo-key" `
  -H "Content-Type: application/json" `
  -H "x-atlas-mode: replay" `
  -H "x-atlas-run-id: my-run" `
  -H "x-atlas-step: 0" `
  -d '{"model":"demo-model","messages":[{"role":"user","content":"hello"}]}'
```

A missing step is `404 recorder_step_missing`; a changed request is `409 replay_divergence`.

Retention:

```powershell
python platform/recorder/purge.py atlas_runs.db 7
```

## Evals

Offline demo, no provider key:

```powershell
python evals/demo.py
```

The demo records 16 tasks x 6 trials, replays all 96, fails a degraded candidate at the gate, and bisects the divergent step.

Full offline eval suite:

```powershell
python -m pytest evals -q
```

Real-provider connectivity spike (needs a key; not an eval):

```powershell
$env:GEMINI_API_KEY = "..."
python evals/spike.py <model> 3 2   # model, tasks, trials
```

The spike writes `results/real/spike.json`, including a `reliability` block, token totals, and latency percentiles. Set `PRICE_IN_PER_MTOK` / `PRICE_OUT_PER_MTOK` to add a cost estimate. `MAX_REQUESTS` is a hard budget: the request that would exceed it is never sent, and the partial result is still written with `stopped_early`. The spike is rate-limited on free tiers; do not present it as a full real-model eval.

## Observability

```powershell
docker compose -f docker-compose.obs.yml up -d
```

- Prometheus: `http://127.0.0.1:9090`
- Grafana: `http://127.0.0.1:3000` (anonymous viewer; admin/atlas for edits)
- Postgres: `127.0.0.1:5432` (atlas/atlas)

Point Prometheus at the gateway with `configs/observability/prometheus.yml`. The gateway must be reachable from the Prometheus container; on Docker Desktop, use `host.docker.internal:8080`.

## Docker

The root compose file builds the gateway image and starts the observability stack:

```powershell
docker compose up --build
```

The gateway container mounts `configs/` read-only and writes its recorder to a named volume. It expects workers on the host. On Docker Desktop, `host.docker.internal` resolves to the host; on Linux, add `extra_hosts: ["host.docker.internal:host-gateway"]`.

## Tests and lint

```powershell
python -m pytest platform workers benchmarks evals -q
uvx ruff check .
```

CI runs both commands; formatting is not enforced.

Coverage:

```powershell
python -m pytest platform workers benchmarks evals --cov=platform --cov=workers --cov=evals --cov-report=term-missing
```

## Load smoke

```powershell
python benchmarks/load_test.py --base-url http://127.0.0.1:8080 --concurrency 16 --requests 200
```

This is a local smoke test, not a capacity benchmark.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `502 upstream_error` | Worker registry URLs; are vLLM/OpenAI-compatible servers running? |
| `401 unauthorized` | Bearer key matches a tenant in the active YAML |
| `403 model_not_allowed` | Tenant `allowed_models` includes the requested model |
| `429 rate_limited` | Tenant RPM; the response includes `Retry-After` |
| `503 recorder_unavailable` | `ATLAS_RECORDER_DB` path is writable; schema migration succeeded |
| `409 replay_divergence` | Request bytes changed; replay is fail-closed by design |
| `/metrics` returns 403 | Use the admin tenant (`ops`) |
| Dashboard shows no events | `/atlas/events` tenant; `ATLAS_ALLOW_QUERY_KEY=1` for EventSource |
| Tracing missing | Set `OTEL_EXPORTER_OTLP_ENDPOINT` or `ATLAS_OTEL_CONSOLE=1`; check collector |
