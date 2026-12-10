# Next phases

Living plan. Each phase: at most 3 deliverables, evidence under `results/`, notes under
`notes/phase-N-explained.md`, then a grill before the next phase starts. Session phases are
numbered separately from the old serving phases (`results/phase1`..`phase8`), so this session's
evidence lives under topic names (`results/replay-gap/`, `results/gate-calibration/`).

## Phase 0: audit (DONE 2026-12-10)

- Evidence: `results/phase0/`. Notes: `notes/phase-0-explained.md`.

## Phase 1: correctness + gate calibration (DONE 2026-12-10)

| # | Deliverable | Commit | Evidence |
| --- | --- | --- | --- |
| 1 | Replay after an unrecorded gateway refusal (F1) | `cf5d7fb` | `results/replay-gap/` |
| 2 | Hard spike request cap that keeps results (F2) | `a97ea47` | `evals/test_spike_cap.py` |
| 3 | Doc corrections (spike row, overhead row, dead reference, Python note) | `4f19742` | `docs/CLAIMS.md` |
| 4 | Gate calibration study (F3 WEAKENED; demo power 50.3%) | `d9cae75` + results commit | `results/gate-calibration/` |

## Open findings (not fixed)

- **F7. A client-side timeout aborts the whole eval.** `run_agent` lets `httpx` timeouts escape;
  `run_eval` gathers without `return_exceptions`. Fix: catch per trial, record `status=client_timeout`,
  and resend the same step (the recorder dedupes an identical step, so that is safe).
- `spike.py` default model `gemini-3.8-flash` differs from the stored artifact (`gemini-3.5-flash`).
  Intentional or not? Ask.

## Phase 2 (proposed, NOT approved): first real-model pass^k at $0

Goal: replace "scripted model only" with one honest real-model reliability number.

Models (sizes are estimates to verify in a smoke test, not measurements):
- **Local: Qwen2.5-3B-Instruct, GGUF Q4_K_M (~2 GB of weights)** on the RTX 3050 4 GB.
  KV cache is small thanks to GQA (36 layers x 2 KV heads x 128 dim x 2 x fp16 is about 36 KB per
  token, so about 0.3 GB at 8k context). Our prompts are under 2k tokens.
- **Colab T4: Qwen2.5-7B-Instruct, GGUF Q4_K_M (~4.7 GB).** fp16 7B (~15 GB of weights) does not
  fit a T4 with room for KV, so stay quantized.
- Same server (llama.cpp `llama-server`, OpenAI-compatible, `--jinja` for Qwen's tool-call
  template) on both machines, so the model is the only variable. Run it **inside WSL2**: Windows
  Application Control already blocks the unsigned `.venv` python and would likely block unsigned
  llama.cpp binaries too.

Design decisions to settle before running:
1. **Sampling.** The agent sends `temperature: 0`. Greedy decoding on one local server makes the
   k trials near-copies, so pass^k = pass@1 by construction. Use T>0 (for example 0.7) with a
   per-trial seed and report the temperature next to every number.
2. **Size from the gate study.** Pick tasks x trials from `results/gate-calibration/` so the gate can
   resolve the effect we would want to detect (3B vs 7B).
3. **Smoke gate first (15 min):** does 3B emit a parseable `tool_calls` on 5 tasks? If it mostly
   fails as `no_tool`, that is itself the honest result. Publish it as such and do not tune the prompt
   until it passes.
4. Budget: $0 (local GPU + free Colab). Request cap via the now-hard `CappedClient` pattern.

Deliverables (max 3): smoke test + server recipe; 3B local pass@1/pass^k with CIs; 7B T4 run and
a paired gate comparison 3B vs 7B.

## Later (ask before starting)

- Failure taxonomy over real-model traces (hand-labeled, then checked against tags).
- Fix F7.
