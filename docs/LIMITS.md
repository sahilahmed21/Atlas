# Limits

Atlas is deliberately honest about where it stops. This page is the current boundary, not a roadmap promise.

## State and scaling

| Limit | Current behavior | What would change it |
| --- | --- | --- |
| RPM | Process-local sliding window, bounded per tenant | Shared Redis/Postgres limiter with atomic acquire |
| In-flight load | Process-local counters | Shared router state or a sidecar/EPP |
| Prefix ownership | Process-local bounded LRU, resets on restart | Consistent hashing with a lease and failure handoff |
| Served counts | Process-local 60 s window | Shared metrics store |
| Request event ring | Process-local bounded deque | Kafka/Redis stream |
| Recorder | SQLite, one writer thread, one file | Postgres or a replicated log; still needs a single-writer contract per run |
| Gateway replicas | One writer per recorder file | Notebook/run-level partitioning or a shared store |

These are not bugs hidden behind a caveat. They are the deliberate scope of a single-node, reproducible project.

## Recorder

- Replay is only as strong as the request hash. A semantically identical request with a different canonical form is a `409`, by design.
- Run closure is best-effort in `finally`. A hard process kill can leave a run `open`.
- The recorder stores prompts and responses in plain bytes. Treat the SQLite file as sensitive data.
- Retention is manual (`python platform/recorder/purge.py <recorder.db> <days>`), not an automatic background policy.
- A schema migration is forward-only. There is no downgrade path.
- Recorder overhead grows with concurrency; the measured numbers are for one machine and an instant fake upstream.

## Evals

- The bundled eval uses a scripted model. It proves the harness, not an LLM's quality.
- There is no LLM judge, no human-labeled failure taxonomy, and no inter-rater agreement.
- The regression gate is calibrated on a small synthetic scenario. It is not a statistical guarantee for a real model.
- `pass^k` is only meaningful when the same task is run multiple times with a stochastic model. The demo uses deterministic trials to make the machinery visible.
- The normalized grader is tested on hand-written phrasings. The one real-model pilot passed strict and normalized grading alike, so it did not stress it.
- Provider runs are subject to rate limits. The free-tier spike produced more `429` errors than answered trials.
- Cost and latency accounting is per call, not per agent trajectory or per dollar.

## Routing

- The router's `cache_signal` is not the engine's automatic prefix-cache hit rate. It is Atlas's own affinity signal.
- Prefix-aware routing has no valid performance evaluation yet; the earlier simulation and live runs are superseded.
- The load gate is a heuristic based on in-flight requests. It is not llm-d EPP or an engine TTFT predictor.
- Least-load can pin to one worker under sequential traffic because in-flight load returns to zero between requests. This is visible in the simulation.
- There is no queueing model, no deadline scheduling, and no multi-node disaggregation.

## Gateway and security

- Authentication is a bearer key with constant-time comparison. There is no OAuth, mTLS, key rotation, or secret manager.
- Tenants and limits are loaded from YAML at startup. There is no admin API for tenant management.
- `/metrics` is admin-only, but there is no per-tenant metrics isolation beyond application labels.
- Request bodies are capped at 1 MiB. Streaming request bodies are not supported.
- There is no audit log, no per-tenant encryption, and no rate limit on admin endpoints beyond the normal tenant limit.
- Demo keys in `configs/tenants/example.yaml` are synthetic and must not be reused.
- CORS is permissive for the local dashboard. Do not expose it publicly unchanged.

## Deployment

- `docker-compose.yml` runs the gateway and observability stack on one host. It is not a production deployment.
- There is no Kubernetes manifest in the supported path. Any KEDA/YAML sketches are not implemented.
- There is no TLS termination, reverse proxy, or horizontal scaling configuration.
- GPU workers are optional. The gateway does not start vLLM for you.

## Testing

- The offline suite uses fakes for workers and providers. It does not exercise a real model, real network, or real GPU.
- GPU experiments under `fundamentals/` are not part of the offline suite and may require Colab, CUDA, and model downloads.
- The suite is not a load test. Use `benchmarks/load_test.py` for a local smoke load.

## What would make the next version stronger

1. A real-model eval with a pinned provider, retries, cost budget, and a labeled failure taxonomy.
2. A shared limiter and run store, or an explicit single-writer partitioning scheme.
3. A recorder replication/export path and a retention policy.
4. Gate calibration against real-model variance. (Synthetic false-positive/power estimates exist: `results/gate-calibration/`.)
5. A production deployment story with TLS, secrets, and per-tenant observability.

Until those exist, the claims in [CLAIMS.md](CLAIMS.md) are the ceiling.
