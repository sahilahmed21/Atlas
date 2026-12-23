# Gate calibration (Phase 1, deliverable 4)

Rerun: `python evals/gate_study.py 1000 12` (35 cells x 1000 simulated baseline/candidate pairs,
12 processes, 664 s on the dev laptop, code at `f1448b9`). Raw: `gate_calibration.csv`,
`stdout.txt`, `run_meta.json`. Method and generator: docstring of `evals/gate_study.py`.
The outcome generator equals the full gateway + agent pipeline trial-for-trial
(`evals/test_gate_study.py`).

**Scope: synthetic Bernoulli outcomes (ScriptedModel's rule), baseline q=0.8, k=6. This is a
property of the gate's statistics, not evidence about any real model.**
Monte Carlo error: each rate has a 95% Wilson interval in the CSV (about ±1 pt near 3%, ±3 pt near 50%).

## 1. False-positive rate (candidate = baseline, independent seeds)

Nominal: the gate fails iff the 95% CI's upper end is below 0, a one-sided 2.5% test.

| Generator | tasks x trials | Gate fail rate | 95% CI |
| --- | --- | ---: | --- |
| uniform | 16 x 6 (demo) | 3.3% | 2.4-4.6% |
| uniform | 16 x 12 | 3.8% | 2.8-5.2% |
| uniform | 32 x 6 | 1.7% | 1.1-2.7% |
| uniform | 32 x 12 | 3.3% | 2.4-4.6% |
| heterogeneous | 16 x 6 | 2.3% | 1.5-3.4% |
| heterogeneous | 32 x 12 | 3.4% | 2.4-4.7% |

Verdict: **false-positive rate 1.7-3.8% against a nominal 2.5%; below 5% in every cell.** It is
mildly anti-conservative in one cell (16 x 12, CI excludes 2.5%), as expected for a percentile
bootstrap over only 16 clusters.

## 2. Power: how often a real drop is caught (independent seeds)

| q_cand | true delta pass^6 | 16x6 (demo) | 16x12 | 32x6 | 32x12 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0.75 | -0.084 | 7.9% | 20.0% | 9.7% | 29.5% |
| 0.70 | -0.144 | 15.3% | 49.3% | 24.9% | 73.5% |
| 0.60 | -0.215 | 32.9% | 92.7% | 63.3% | 99.7% |
| 0.50 | -0.246 | **50.3%** | 99.8% | 85.9% | 100% |

Verdicts:
- **The demo's headline catch is a coin flip.** At the demo's configuration (16 tasks x 6 trials)
  the gate catches the demo's own 0.8 -> 0.5 drop **50.3%** of the time. `evals/demo.py` shows one
  draw that happened to be caught.
- **For this estimator, trials buy more power than tasks.** At the same 192-trial budget,
  16 x 12 catches 0.8 -> 0.7 in 49.3% of pairs vs 24.9% for 32 x 6. With n = k = 6, per-task pass^6 is
  all-or-nothing (0 or 1); n = 12 > k makes it graded. **Boundary:** shown for uniform difficulty only.
  The heterogeneous generator was not run at 16 x 12 or 32 x 6, and between-task variance makes
  tasks more valuable, so this is not claimed in general.
- To reach about 80% power against a 0.8 -> 0.7 drop, you need more than 32 x 12 (73.5%).

## 3. Does the demo's seed coupling flatter the gate? (Phase 0 finding F3)

Coupled = same seed for baseline and candidate, as in `evals/demo.py`; 16 x 6, uniform.

| q_cand | independent | coupled |
| --- | ---: | ---: |
| 0.80 | 3.3% | 0.0% (identical rows, by construction) |
| 0.75 | 7.9% | 3.0% |
| 0.70 | 15.3% | 17.6% |
| 0.60 | 32.9% | 42.9% |
| 0.50 | 50.3% | 54.4% |

Verdict: **F3 WEAKENED.** Coupling removes false positives entirely and raises power by 2-10 pt at
larger drops, but it *lowers* power at 0.75. It is not the main reason the demo looks good; the
small sample is (finding above). The mechanism at 0.75: coupled per-task deltas are only 0 or -1,
so with about 1.3 failing tasks out of 16 a bootstrap resample often draws none, the CI's upper end
lands exactly on 0, and the strict `hi < 0` rule passes.

## 4. Heterogeneous difficulty (sensitivity check, synthetic)

Per-task q_t ~ Beta(4, 1) with mean 0.8, the same shift for every task. FPR stays 2.3-3.4%. Power
is not directly comparable to the uniform table, because the same q shift gives a larger true
pass^6 delta (-0.117 vs -0.084 at 0.75). Not used for any claim beyond "FPR holds".

## Not claimed

- Anything about real models, real task difficulty distributions, or k other than 6.
- Coverage of the bootstrap CI itself (only the gate's fail rate was measured).
