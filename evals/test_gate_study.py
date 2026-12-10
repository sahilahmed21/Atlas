"""The gate study's shortcut must equal the real pipeline, and its cells must behave sanely."""

import asyncio

from gate_study import Cell, rows, run_cell, scripted_passes, wilson
from harness import KEY, MODEL, Gateway
from runner import run_eval
from scripted_model import ScriptedModel
from store import ResultStore
from tasks import TASKS


def test_shortcut_matches_the_full_gateway_and_agent_pipeline_trial_for_trial(tmp_path):
    seed, q, tasks, trials = 7, 0.6, TASKS[:4], 5
    gw = Gateway(tmp_path, ScriptedModel(q=q, seed=seed))
    store = ResultStore(tmp_path / "r.db")

    async def go():
        async with gw.client() as client:
            await run_eval(client=client, model=MODEL, api_key=KEY, tool=gw.tool, db_path=gw.db,
                           eval_id="e", k=trials, tasks=tasks, store=store)

    try:
        asyncio.run(go())
        real = {(r["task_id"], r["trial"]): r["passed"] for r in store.rows("e")}
    finally:
        store.close()
        gw.close()

    simulated = {(t.id, i): scripted_passes(seed, t.id, i, q) for t in tasks for i in range(trials)}
    assert real == simulated
    assert 0 < sum(real.values()) < len(real)  # both outcomes occur, so the check is not vacuous


def test_coupled_null_never_fails_and_has_zero_delta():
    r = run_cell(Cell("uniform", "coupled", 16, 6, 0.8), reps=20)
    assert r["gate_fail_rate"] == 0.0 and r["mean_observed_delta"] == 0.0


def test_coupled_candidate_passes_are_a_subset_of_baseline_passes():
    ids = {t.id: None for t in TASKS[:16]}
    base = rows(3, {t: 0.8 for t in ids}, 6)
    cand = rows(3, {t: 0.5 for t in ids}, 6)
    assert all(b["passed"] or not c["passed"] for b, c in zip(base, cand))


def test_large_drop_is_caught_and_true_delta_is_negative():
    r = run_cell(Cell("uniform", "independent", 32, 12, 0.5), reps=20)
    assert r["true_delta_pass_hat_k"] < -0.2 and r["gate_fail_rate"] > 0.5


def test_wilson_interval_brackets_the_rate():
    lo, hi = wilson(5, 100)
    assert lo < 0.05 < hi and 0.0 <= lo and hi <= 1.0
    assert wilson(0, 50)[0] == 0.0
