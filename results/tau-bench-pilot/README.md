# tau-bench retail pilot (2026-12-24): incomplete

[tau2-bench](https://github.com/sierra-research/tau2-bench) at commit `9daa383`, retail domain,
10 tasks x 3 trials, `--communicate-scorer substring`. It ran on its own, **not** through Atlas, so
nothing here is recorded or replayable. Every run was cut short by the Gemini free-tier limit of
500 requests per day per model (or 15 per minute). Per-trial rows: [`trials.csv`](trials.csv).

| Run | Agent | Simulated user | Passed | Failed | Unscored (quota) |
| --- | --- | --- | ---: | ---: | ---: |
| smoke (1 task) | 3.1-flash-lite | 3.1-flash-lite | 1 | 0 | 0 |
| pilot30 | 3.1-flash-lite | 3.1-flash-lite | 0 | 0 | 30 |
| pilot30b (stopped) | 3.1-flash-lite | 3.5-flash-lite | 1 | 1 | 3 |
| pilot30d | 3.1-flash-lite | 3.5-flash-lite | 6 | 3 | 21 |
| pilot35 (stopped) | 3.5-flash-lite | 3.5-flash-lite | 0 | 2 | 6 |

Do not quote a pass rate from this: the scored trials are few, not a random sample of the plan, and
the runs differ in models. Rows must not be pooled across runs.
