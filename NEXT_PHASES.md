# Next phases

Living plan. Each phase: at most 3 deliverables, evidence under `results/`, notes under
`notes/phase-N-explained.md`, then a grill before the next phase starts.

## Phase 0: audit (DONE 2026-12-10)

- Evidence: `results/phase0/`. Notes: `notes/phase-0-explained.md`.
- Headline: suite green (188 passed), demo reproduces, serving CSVs match claims.
- Open findings: F1 replay breaks after an unrecorded gateway 429/503; F2 spike cap is soft and
  loses results; F3 demo gate is coupled (CRN); F4 overhead claim mislabeled; CLAIMS spike row wrong.

## Phase 1: proposed, awaiting approval

1. Fix F1 with a record→throttle→replay regression test.
2. Gate calibration: FPR and power with independent seeds (`results/phase1-gate/`).
3. Doc corrections (CLAIMS spike + overhead rows, spike cap F2).

## Later (ask before starting)

- Real-model pass^k on a local small model via an OpenAI-compatible server, $0 spend.
- Failure taxonomy over real-model traces.
