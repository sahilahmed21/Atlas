# Phase 1: correctness fixes + gate calibration, explained

Date: 2026-12-10. Commits: `0657722`, `6152d73` (your WIP, committed first, unmodified), `cf5d7fb`
(replay gap), `a97ea47` (spike cap), `4f19742` (docs), `d9cae75` (gate study code), plus the
results/docs commit. Suite: 198 passed, ruff clean.

## D1. Replay after an unrecorded gateway refusal

**Problem.** The gateway answers some requests *before* recording anything: the RPM 429
(`app.py`, after the record lookup) and the recorder-failure 503. The agent advanced its step
counter on every HTTP request, so the run had a hole and replay failed at the hole.

**Decision: the `Retry-After` contract.** A gateway response that carries `Retry-After` was not
recorded, so it is resent at the same step. Every other response in record mode is recorded and
advances the step. The agent now has two counters: `requests` (everything sent, for budgets and
reporting) and `step` (recorded positions in the run).

Why it is safe to resend the same step: the recorder is idempotent on `(tenant, run, step)` plus
the request hash. If a refused request somehow *had* been recorded, resending the identical body
returns the stored response instead of a conflict.

**Alternatives rejected.**
- *Record the 429 as a step.* The recorder stores the body, not the headers, so a replayed 429
  has no `Retry-After`. The agent then treats it as an `http_error`, which costs a turn it did not
  cost while recording, and the runs diverge. It would also put load-dependent infrastructure noise
  into the agent's history: the same agent under more load would get a different recording.
- *Apply RPM in replay too.* Replay would then depend on wall-clock time, and the hole is still there.
- *Gateway returns an explicit `x-atlas-recorded: 0`.* That works, but it is a new header for
  information `Retry-After` already carries. Worth doing if a refusal without `Retry-After` is ever
  added: the contract is implicit, and that is its weakness (see attack 1).

**Failure modes left.** A client-side timeout (F7) is not covered, and it aborts the whole eval.
The contract depends on every unrecorded refusal setting `Retry-After`; a future 503 path that
forgets it brings the bug back. A test pins the two current sources.

## D2. Hard spike cap

**Problem.** The cap was checked between runs (one run could overshoot by `max_steps` x retries),
and tripping it raised `SystemExit` inside `main()`, so `spike.json` was never written.

**Decision.** `CappedClient` wraps the HTTP client and refuses the request that *would* exceed the
cap, before sending it. It counts gateway requests, an upper bound on provider calls (throttled
requests never reach the provider). `main()` catches the refusal, records
`stopped_early = {reason, cap, requests_sent, unfinished_run}`, and returns normally. The
unfinished run is not scored: a half run is neither a pass nor a fail.

**Rejected.** Counting provider calls inside the gateway (more precise, but it couples the
gateway to one script's budget); `try/finally` that writes on *any* exception (it would hide real
bugs inside "partial results").

## D3. Docs

Fixed the false spike row (8 trials / 5 errors → 6 / 3), re-labeled the overhead claim (the 1-run
cost is inside the noise: the p95 delta is negative), marked an unbacked overhead row "not
claimed", fixed a reference to a nonexistent `faults.py`, and added the Python 3.12.10 note.

## D4. Gate calibration

**Decision: test the shipped `gate.compare`, not a re-implementation.** Outcomes come from
ScriptedModel's exact success rule, and a test proves that equals the full pipeline trial by trial.
That is what makes 35,000 replications take 11 minutes (664 s, 12 processes) instead of what I
roughly estimate as hours through the gateway (unmeasured).

**Results** (`results/gate-calibration/README.md`):
- False-positive rate 1.7-3.8% vs nominal 2.5%. OK, slightly anti-conservative at 16 tasks.
- **The demo's catch is a coin flip: 50.3% power** for its own drop at 16 x 6.
- Same 192-trial budget: 16 x 12 → 49.3% power at 0.8 → 0.7, vs 24.9% for 32 x 6 (uniform only).
- **My own Phase 0 finding F3 is WEAKENED.** Seed coupling changes power by -5 to +10 points; the
  small sample is the real problem. I said "coupling flatters the gate"; the data says "mostly no".

**Why trials beat tasks here.** With n = k = 6, the unbiased per-task pass^6 is C(c,6)/C(6,6),
which is 1 if all 6 passed and 0 otherwise. One unlucky trial flips a task. With n = 12 it is
C(c,6)/C(12,6), which is graded, so each task carries more information.

**Rejected.** Running every replication through the gateway (same answer, much slower; not measured);
analytic power formulas (the gate is a bootstrap, so you would be testing the formula, not the
code); more cells (scope).

## What an expert would attack

1. "Your contract is implicit. What enforces 'unrecorded implies Retry-After'?" Only tests on the
   two current sources. An explicit header would be stronger.
2. "FPR 3.8% with a CI that excludes 2.5%: your gate is miscalibrated." Mildly, at 16 tasks; a
   BCa or studentized bootstrap, or a permutation test, would be the fix to evaluate.
3. "Uniform q has zero between-task variance, so of course trials beat tasks." Correct; the claim
   is bounded to uniform, and the heterogeneous cells needed to generalize it were not run.
4. "Power at k = 6 says nothing about k = 8." Correct; not claimed.
5. "The bootstrap seed is fixed at 0, so you measured one bootstrap per dataset." Yes. Monte Carlo
   error from the bootstrap itself is folded into the fail rate, which is what a user experiences.
