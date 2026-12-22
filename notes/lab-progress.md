# Lab implementation ledger

Status per phase: todo | doing | done | blocked. Agents update this after each step so a restarted
agent can continue. Orchestrator runs agents one at a time, in order.

| Agent | Phases | Status | Task id | Notes |
| --- | --- | --- | --- | --- |
| A1 | S0, S1 | S1 done, S0 blocked (needs GPU run) | node:delegated-task:command%3Amcp%3A40535f6b-c837-44d5-9f07-f17716151308%3Adelegate-task%3A4ba25b92-c7cd-40c0-a6f3-aaebe25d3184 | 2026-12-22: `pytest platform workers benchmarks evals` 227 passed, 3 skipped; ruff clean excluding untracked brag-output. S0 script + notebook written, never run on 2 GPUs: commit and push, set REPO_URL, run on Kaggle T4x2, keep s0_report.json. A2 does not depend on the GPU run. All uncommitted |
| A2 | S2, S3 | done | node:delegated-task:command%3Amcp%3Af5757083-357f-4c62-a7e9-537cfa36c82e%3Adelegate-task%3Adc19088d-453b-4041-87f7-a4c29046c18d | 2026-12-22: `lab/` added; `pytest platform workers benchmarks evals lab` 251 passed, 3 skipped; `uvx ruff check . --exclude brag-output` clean. Stub only, never run against real vLLM (unverified: `cache_config_info` `block_size` label, `/tokenize`). Decide before freeze: a null result within the A/A band reports INCONCLUSIVE, never REFUTED. Eval run/analysis is S6. All uncommitted |
| A3 | S4, S5 | S4 done, S5 prepared (not run: needs GPU and user approval) | node:delegated-task:command%3Amcp%3A18534ba4-0b1b-45f2-bd87-a79a923c01c9%3Adelegate-task%3Af0c3b31b-f9b7-4610-9f27-cdf6e3071610 | 2026-12-22: `lab/ui`, `lab/schemas.py`, `lab/capacity.py`, `lab/experiments/`, `lab/README.md`, `notebooks/kaggle/s5_routing.ipynb`, CI `ui` job. `pytest platform workers benchmarks evals lab` 256 passed, 3 skipped (first run: 1 failure in the timing-based stub A/A test, passed alone and on rerun). Ruff clean excluding brag-output, `npm run build` ok, UI checked in Chrome on a synthetic bundle. No experiment result exists. User decides before freeze: main prediction, null-result rule, model, gate margin, 5x capacity rule. All uncommitted |
| A4 | S6, S7 | S6 done (code only, no model run), S7 done | node:delegated-task:command%3Amcp%3Aac56c51e-0bd6-4128-9d16-214d3b363240%3Adelegate-task%3A3cab3deb-1d04-409c-8e00-e852bd06bac3 | 2026-12-22: eval run/bundle/analysis, eval + inspector pages, `evals/test_infra_outcomes.py`, `lab/test_eval.py`, `eval-qwen.draft.json`, `s6_eval.ipynb`, docs marked superseded. `pytest platform workers benchmarks evals lab` 283 passed, 3 skipped; ruff clean excluding brag-output; `npm run build` ok; UI pages NOT checked in a browser. Stub A/A test still flaky (1 of 8 runs, about 5.8% vs 5% bound, cause unknown; bound unchanged). Gaps: eval manifest lacks model/tokenizer hash and server launch args; user must approve eval prediction, temperature and max_skipped_tasks. All uncommitted |

Auto-resume scheduled task disabled (all agents finished).

2026-12-22, review follow-up (inline): runner now launches eval servers itself (only those bundles are
primary), stops server worker processes and waits for idle GPUs, gateway serialises a resent step,
unreadable replies and upstream 400s are scored, non-calibration routing specs need a calibration
bundle. 301 passed, 4 skipped; ruff clean; UI builds. Never run on a GPU. All uncommitted.
