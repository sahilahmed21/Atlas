"""Experiment specs: validation and the content hash that preregistration freezes."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from tasks import GRADER_VERSION, TASKS

Metric = Literal["p50_ttft_ms", "p95_ttft_ms", "p50_latency_ms", "p95_latency_ms", "engine_hit_pct"]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Condition(_Model):
    workload: Name
    rate: float


class Prediction(_Model):
    metric: Metric
    contrast: tuple[Name, Name]  # (treatment arm, baseline arm)
    direction: Literal["lower", "higher"]
    threshold_pct: float = Field(ge=0)
    condition: Condition


class AnalysisRule(_Model):
    unit: Literal["block"] = "block"
    stat: Literal["median_paired_pct_diff"] = "median_paired_pct_diff"
    ci: Literal["bootstrap95"] = "bootstrap95"
    aa_rule: Literal["ci_excludes_aa"] = "ci_excludes_aa"
    bootstrap_samples: int = Field(2000, ge=100, le=100_000)


class Arm(_Model):
    name: Name
    strategy: Literal["round_robin", "least_load", "prefix_aware"]
    load_margin: int = Field(0, ge=0)


class Workload(_Model):
    name: Name
    hot_share: float | None = Field(None, gt=0, le=1)  # None = uniform over prefixes


class Design(_Model):
    arms: list[Arm] = Field(min_length=1, max_length=8)
    aa: Name  # arm that is run a second time in every block
    workloads: list[Workload] = Field(min_length=1, max_length=8)
    prefixes_kv_multiple: float = Field(gt=0)  # total prefix tokens / one replica's KV tokens
    prefix_tokens: int = Field(ge=32)
    suffix_tokens: int = Field(ge=1)
    output_tokens: int = Field(ge=1)
    kv_blocks_per_replica: int = Field(ge=8)
    capacity_rps: float = Field(gt=0)  # measured by the calibration experiment
    calibration_bundle: str | None = None
    rates: list[Annotated[float, Field(gt=0)]] = Field(min_length=1, max_length=16)
    requests_per_cell: int = Field(ge=1, le=100_000)
    warmup_s: float = Field(ge=0)
    blocks: int = Field(ge=1, le=100)
    seed: int = 0


class Environment(_Model):
    model: str
    revision: str | None = None
    vllm_version: str
    gpus: int = Field(ge=1, le=2)
    max_model_len: int = Field(ge=256)


class Validity(_Model):
    max_error_pct: float = Field(ge=0)
    max_rate_deviation_pct: float = Field(ge=0)
    max_invalid_blocks: int = Field(ge=0)


class RoutingSpec(_Model):
    kind: Literal["routing"] = "routing"
    hypothesis: str = Field(min_length=1)
    prediction: Prediction
    analysis: AnalysisRule = AnalysisRule()
    design: Design
    environment: Environment
    validity: Validity

    @model_validator(mode="after")
    def _references_exist(self) -> RoutingSpec:
        d, p = self.design, self.prediction
        arms = [a.name for a in d.arms]
        workloads = [w.name for w in d.workloads]
        if len(set(arms)) != len(arms) or len(set(workloads)) != len(workloads):
            raise ValueError("arm and workload names must be unique")
        if len(set(d.rates)) != len(d.rates):
            raise ValueError("rates must be unique")
        if d.aa not in arms or not set(p.contrast) <= set(arms):
            raise ValueError("aa and prediction.contrast must name designed arms")
        if p.contrast[0] == p.contrast[1]:
            raise ValueError("prediction.contrast needs two different arms")
        if p.condition.workload not in workloads or p.condition.rate not in d.rates:
            raise ValueError("prediction.condition must be a designed workload and rate")
        return self


class Serving(_Model):
    """How the runner launches eval model servers."""

    vllm_version: str
    max_model_len: int = Field(ge=256)
    tool_call_parser: str = "hermes"


class EvalArm(_Model):
    name: Name
    model: str
    revision: str | None = Field(None, pattern=r"^[0-9a-f]{40}$")  # a commit, never a branch
    quantization: str | None = None
    # Set: an already-running server, which the Lab cannot verify (exploratory only).
    endpoint: str | None = None  # OpenAI-compatible base URL, ending in /v1
    # Name of the variable holding a hosted endpoint's key. The key itself never enters a spec.
    api_key_env: str | None = Field(None, pattern=r"^[A-Z][A-Z0-9_]*_API_KEY$")
    send_seed: bool = True  # False for APIs that reject `seed` (Gemini)

    @field_validator("endpoint")
    @classmethod
    def _plain_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        url = urlsplit(value)
        # The spec is stored and shared inside bundles, so it must not carry credentials.
        secret = url.username is not None or url.password is not None
        if url.scheme not in ("http", "https") or not url.hostname or secret or url.query:
            raise ValueError("endpoint must be an http(s) URL without credentials or query")
        return value

    @model_validator(mode="after")
    def _key_needs_https(self) -> EvalArm:
        if self.api_key_env and not (self.endpoint or "").startswith("https://"):
            raise ValueError("api_key_env needs an https endpoint")
        return self


class EvalPrediction(_Model):
    metric: Literal["pass_at_1", "pass_hat_k"]
    contrast: tuple[Name, Name]  # (treatment arm, baseline arm)
    direction: Literal["lower", "higher"]
    threshold_points: float = Field(ge=0, le=100)  # percentage points of the pass rate


class EvalSpec(_Model):
    kind: Literal["eval"]
    hypothesis: str = Field(min_length=1)
    arms: list[EvalArm] = Field(min_length=2, max_length=8)
    serving: Serving | None = None
    temperature: float = Field(gt=0)  # at 0, repeat trials are near copies and pass^k says nothing
    seed_base: int
    tasks: list[Name] = Field(min_length=1, max_length=500)
    k: int = Field(ge=1, le=100)  # trials per task
    grader_primary: Literal["strict", "normalized"]
    grader_version: str
    infra_retry_max: int = Field(ge=0, le=10)
    max_skipped_tasks: int = Field(0, ge=0)  # more tasks with a missing trial than this: INVALID
    comparison: Literal["paired_by_task"] = "paired_by_task"
    prediction: EvalPrediction

    @model_validator(mode="after")
    def _references_exist(self) -> EvalSpec:
        arms = [a.name for a in self.arms]
        if len(set(arms)) != len(arms) or len(set(self.tasks)) != len(self.tasks):
            raise ValueError("arm names and tasks must be unique")
        launched = [a for a in self.arms if a.endpoint is None]
        if launched and (self.serving is None or any(a.revision is None for a in launched)):
            raise ValueError("an arm without an endpoint needs a revision and spec.serving")
        treatment, baseline = self.prediction.contrast
        if treatment == baseline or not {treatment, baseline} <= set(arms):
            raise ValueError("prediction.contrast needs two different designed arms")
        return self


def eval_problems(spec: EvalSpec) -> list[str]:
    """What stops this spec from running with the current code. Checked at freeze and preflight,
    not on parse, so an old frozen experiment stays readable after the grader moves on."""
    problems = []
    unknown = sorted(set(spec.tasks) - {t.id for t in TASKS})
    if unknown:
        problems.append(f"unknown tasks: {unknown}")
    if spec.grader_version != GRADER_VERSION:
        problems.append(f"grader_version must be {GRADER_VERSION!r}")
    return problems


def trial_seed(spec: EvalSpec, task: str, trial: int) -> int:
    return spec.seed_base + spec.tasks.index(task) * spec.k + trial


def parse_spec(raw: Any) -> RoutingSpec | EvalSpec:
    model = EvalSpec if isinstance(raw, dict) and raw.get("kind") == "eval" else RoutingSpec
    return model.model_validate(raw)


def canonical(spec: BaseModel) -> str:
    return json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def spec_hash(spec: BaseModel) -> str:
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()
