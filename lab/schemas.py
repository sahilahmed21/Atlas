"""Response shapes, declared for OpenAPI so the UI types are generated rather than hand-written.

Documentation only: handlers still return plain dicts. lab/test_ui_api.py checks they agree.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from lab.spec import EvalSpec, RoutingSpec

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "abandoned"]
BundleClass = Literal["primary", "exploratory"]


class _Model(BaseModel):
    # "class" is a keyword: the field is class_ and serializes as "class".
    model_config = ConfigDict(extra="forbid", alias_generator=lambda name: name.rstrip("_"))


class Budget(_Model):
    cells_per_block: int
    blocks: int
    requests: int
    load_seconds: float


class Experiment(_Model):
    id: int
    kind: Literal["routing", "eval"]
    status: Literal["draft", "frozen", "archived"]
    spec: RoutingSpec | EvalSpec
    spec_hash: str | None
    created_at: float
    frozen_at: float | None


class ExperimentList(_Model):
    experiments: list[Experiment]


class Job(_Model):
    id: int
    experiment_id: int
    resource: str
    status: JobStatus
    idempotency_key: str
    pid: int | None
    out_dir: str | None
    created_at: float
    finished_at: float | None
    error: str | None


class Replica(BaseModel):
    """Bundle rows allow extra keys, so this one does too."""

    block: int
    replica: int
    gpu: int | None
    num_gpu_blocks: int
    block_size: int


class ArmServer(BaseModel):
    """A model server an eval runner launched; bundle rows allow extra keys."""

    arm: str
    gpu: int
    model: str
    revision: str
    tokenizer_sha256: str
    vllm_version: str


class Environment(_Model):
    target: str
    gpus: list[str]
    driver: str | None
    git: dict[str, Any] | None
    tokenizer_sha256: str | None
    foreign_processes: list[str] | None
    resolved_workload: dict[str, Any]
    replicas: list[Replica]
    arm_servers: list[ArmServer] | None = None


class StoredBundle(_Model):
    hash: str
    class_: BundleClass
    imported_at: float
    environment: Environment


class ExperimentDetail(Experiment):
    budget: Budget | None
    jobs: list[Job]
    bundles: list[StoredBundle]


class FreezeResult(_Model):
    spec_hash: str
    budget: Budget | None


class ImportResult(_Model):
    bundle_hash: str
    experiment_id: int
    class_: BundleClass


class Cell(_Model):
    block: int
    cell: str
    workload: str
    rate: float
    arm: str
    aa: bool
    requests: int
    errors: int
    error_pct: float | None
    rate_deviation_pct: float | None
    engine_hit_pct: float | None
    p50_ttft_ms: float | None
    p95_ttft_ms: float | None
    p50_latency_ms: float | None
    p95_latency_ms: float | None
    valid: bool


class Contrast(_Model):
    workload: str
    rate: float
    arm: str
    baseline: str
    metric: str
    diffs: list[float]
    median_pct: float
    ci_pct: list[float]
    predicted: bool


class AaBand(_Model):
    band_pct: float | None
    diffs: list[float]


class ValidityProblem(_Model):
    block: int | None
    cell: str | None = None
    problem: str


class Analysis(_Model):
    cells: list[Cell]
    contrasts: list[Contrast]
    aa_band: dict[str, AaBand]
    validity: list[ValidityProblem]
    verdict: Literal["CONFIRMED", "REFUTED", "INCONCLUSIVE", "INVALID"]


class Metric(_Model):
    mean: float
    ci95: list[float]


class GraderSummary(_Model):
    tasks: int
    pass_at_1: Metric | None
    pass_hat_k: Metric | None


class EvalArmSummary(_Model):
    arm: str
    trials: int
    scored: int
    unscored: dict[str, int]
    strict: GraderSummary
    normalized: GraderSummary
    failure_tags: dict[str, int]


class Gate(_Model):
    candidate: str
    baseline: str
    grader: Literal["strict", "normalized"]
    delta: float
    lo: float
    hi: float
    passed: bool
    skipped: list[str]


class EvalContrast(_Model):
    arm: str
    baseline: str
    metric: str
    grader: str
    tasks: int
    delta_points: float
    ci_points: list[float]


class Trial(_Model):
    bundle: str
    arm: str
    task: str
    trial: int
    attempt: int
    seed: int | None
    run_id: str | None
    status: str
    scored: bool
    passed_strict: bool | None
    passed_normalized: bool | None
    tags: list[str]
    final_text: str | None


class EvalAnalysis(_Model):
    grader_primary: Literal["strict", "normalized"]
    grader_version: str
    k: int
    arms: list[EvalArmSummary]
    gates: list[Gate]
    contrast: EvalContrast | None
    trials: list[Trial]
    validity: list[ValidityProblem]
    verdict: Literal["CONFIRMED", "REFUTED", "INCONCLUSIVE", "INVALID"]


class ToolCall(_Model):
    name: str
    arguments: str


class Message(_Model):
    content: str | None
    tool_calls: list[ToolCall]


class RunStep(_Model):
    step: int
    req_hash: str
    resp_status: int
    is_stream: bool
    worker_id: str | None
    ttft_ms: float | None
    completion_ms: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    fault: str | None
    outcome: str
    ts: float
    # Only with ?content=true
    message: Message | None = None
    error: str | None = None
    tool_results: list[str] | None = None


class Run(_Model):
    run_id: str
    status: str
    created_at: float
    steps: list[RunStep]
    has_more: bool
    next_step: int


class GatewayEvent(BaseModel):
    """Mirrors observability.RequestEvent; unknown keys from a newer gateway are allowed."""

    id: int
    ts: float
    tenant_id: str
    strategy: str
    worker_id: str
    reason: str
    cache_signal: str
    outcome: str
    ttft_ms: float | None
    completion_ms: float | None
    tokens_per_s: float | None
    queue_depth: float


class GatewaySnapshot(BaseModel):
    events: list[GatewayEvent]
    scope: str
