"""Eval runner: k trials per task, bounded concurrency, one gateway run per trial."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from agent import run_agent
from report import UNSCORED
from sql_tool import SqlTool
from store import ResultStore
from tasks import GRADER_VERSION, Task, grade, grade_normalized, ground_truth


async def run_eval(
    *,
    client: httpx.AsyncClient,
    model: str,
    api_key: str,
    tool: SqlTool,
    db_path: str | Path,
    eval_id: str,
    k: int,
    tasks: list[Task],
    store: ResultStore,
    concurrency: int = 8,
    mode: str = "record",
    run_prefix: str | None = None,
    max_steps: int = 8,
    fault_seed: int | None = None,
    fault_rate: float | None = None,
    pacer: Any = None,
    provider_backoff_s: float = 5.0,
    temperature: float = 0,
    seed_base: int | None = None,
    infra_retry_max: int = 0,
    grader: str = "strict",
) -> None:
    """mode='replay' re-runs recorded trials (run_prefix = the recorded eval_id) without the model.

    A trial that fails for an infrastructure reason is rerun up to `infra_retry_max` times with the
    same seed, then stored unscored. No trial's failure stops the others.
    """
    truth = ground_truth(db_path)
    prefix = run_prefix or eval_id
    gate = asyncio.Semaphore(concurrency)
    auth = {"Authorization": f"Bearer {api_key}"}

    async def attempt_trial(task: Task, trial: int, run_id: str, seed: int | None) -> dict:
        try:
            result = await run_agent(
                client, model=model, question=task.question, tool=tool, run_id=run_id,
                api_key=api_key, max_steps=max_steps, mode=mode, user_tag=f"{task.id}#{trial}",
                fault_seed=fault_seed, fault_rate=fault_rate, pacer=pacer,
                provider_backoff_s=provider_backoff_s, temperature=temperature, seed=seed,
            )
            answered = result.status == "answered"
            scored = result.status not in UNSCORED
            graded = {
                "strict": answered and grade(truth[task.id], result.final_text),
                "normalized": answered and grade_normalized(truth[task.id], result.final_text),
            }
            tags = list(result.tags)
            if scored and not graded[grader]:
                tags.append("wrong_answer" if answered else "no_answer")
            return {
                "status": result.status, "requests": result.requests,
                "tool_calls": result.tool_calls, "tags": tags, "final_text": result.final_text,
                "scored": scored, "passed": graded[grader],
                "passed_strict": graded["strict"] if scored else None,
                "passed_normalized": graded["normalized"] if scored else None,
            }
        except Exception as exc:  # noqa: BLE001 - isolate the trial; reported, never scored
            return {
                "status": "trial_error", "requests": 0, "tool_calls": 0,
                "tags": [f"trial_error:{type(exc).__name__}"], "final_text": None,
                "scored": False, "passed": False, "passed_strict": None, "passed_normalized": None,
            }
        finally:
            if mode == "record":
                with suppress(Exception):  # closing is housekeeping; it must not fail the trial
                    await client.post(f"/atlas/runs/{run_id}/end", headers=auth)

    async def one(index: int, task: Task, trial: int) -> None:
        # Distinct per (task, trial) and independent of the arm, so arms stay paired.
        seed = None if seed_base is None else seed_base + index * k + trial
        retried: list[str] = []
        async with gate:
            for attempt in range(infra_retry_max + 1):
                run_id = f"{prefix}/{task.id}/{trial}" + (f"/a{attempt}" if attempt else "")
                row = await attempt_trial(task, trial, run_id, seed)
                if row["status"] not in UNSCORED or attempt == infra_retry_max:
                    break
                retried.append(f"retried:{row['status']}")
        store.add({
            "eval_id": eval_id, "task_id": task.id, "trial": trial, "run_id": run_id,
            "attempt": attempt, "seed": seed, "grader_version": GRADER_VERSION,
            **row, "tags": retried + row["tags"],
        })

    await asyncio.gather(*(one(n, t, i) for n, t in enumerate(tasks) for i in range(k)))
