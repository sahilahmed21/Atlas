# Phase 0 audit evidence (2026-12-10)

Raw outputs from the read-only audit of branch `agent-recorder-evals` at `5669742` **plus the
uncommitted working tree** (changes to `evals/agent.py`, `evals/harness.py`, `evals/spike.py`, and
the untracked `evals/test_agent_hardening.py`). Environment: Windows 11, system CPython 3.12.10
(the `.venv` interpreter is blocked by Windows Application Control on this machine).

| File | Command (from repo root, PowerShell) | Result |
| --- | --- | --- |
| `pytest_full.txt` | `python -m pytest platform workers benchmarks evals -q -p no:cacheprovider` | **188 passed**, 1 deprecation warning |
| `pytest_durations.txt` | same + `--durations=12` | 188 passed; slowest test 10.21 s (`evals/test_demo.py`) |
| `ruff.txt` | `uvx ruff check .` | All checks passed |
| `demo.json` | `python evals/demo.py > results/phase0/demo.json` | `replay_identical: true`, `model_calls_during_replay: 0`, pass@1 0.8125, pass^6 0.3125, gate failed (delta -0.3125, CI [-0.5625, -0.125]) |
| `repro_throttle_gap.txt` | `python results/phase0/repro_throttle_gap.py .` | Recorded steps `[0, 2]`; replay status `replay_error` |

Suite wall time varied between runs (122.5 s and 74.2 s on the same machine), so no runtime figure
is claimed.

CI on GitHub: last run on this branch (`47574219833`, 2026-12-05) succeeded, but it ran on the
committed tree, **not** on the uncommitted changes audited here.
