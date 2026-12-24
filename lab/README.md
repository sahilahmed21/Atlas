# Atlas Lab

Design: `notes/lab-architecture.md`.

## Run the Lab

```bash
npm ci --prefix lab/ui && npm run build --prefix lab/ui
python -m lab.api --data-dir lab-data        # http://127.0.0.1:8400
```

Without a build only the API is served. The live gateway page needs `ATLAS_GATEWAY_KEY` (and
`ATLAS_GATEWAY_URL` if the gateway is not on `http://127.0.0.1:8000`). A non-loopback `--host`
needs `ATLAS_LAB_TOKEN`; the UI then asks for it once.

After an API change: `npm run types --prefix lab/ui` and commit `lab/ui/src/schema.ts`.

## S5 routing experiment

No result exists yet. `lab/experiments/calibration.json` is ready to freeze.
`lab/experiments/routing-main.draft.json` is a **draft**: its prediction is not approved, and it
cannot be frozen until the calibration hash placeholder is replaced.

Prerequisite: the S0 smoke (`notebooks/kaggle/s0_gpu_smoke.ipynb`) passes on Kaggle T4 x2. The
runner has only ever run against stub workers, so expect to fix things on the first real run.
The code must be committed and pushed.

### 1. Calibration

1. In the Lab, **New experiment**, paste `calibration.json`, **Save draft**, **Freeze**. Note the
   spec hash.
2. Run `notebooks/kaggle/s5_routing.ipynb` with that hash. Load alone is about 2.1 h for 5 blocks;
   server start-up and reset probes are extra (estimate, not measured). Kaggle stops a session at
   12 h and has a weekly GPU quota.
3. Download `bundle-<hash>.zip`, then **Import bundle** in the Lab.
4. The notebook prints `capacity_rps` from the rule written in the spec. `NONE` or `NOT REACHED`
   means the sweep must change: that is a new spec, frozen and run again.

The calibration's verdict is meaningless (both arms are round robin).

### 2. Main experiment (only after you approve the prediction)

Decide first:

- The prediction: gated prefix-aware lowers p95 TTFT against round robin by at least 15% on the
  uniform workload at 0.7x capacity, 1.5x KV pressure.
- What a tight null result means. Today it reports `INCONCLUSIVE`, never `REFUTED`.
- The model (0.5B, the one S0 checks) and the gate margin (`load_margin: 4`, chosen without data).

Then copy the draft to `lab/experiments/routing-main.json` and change:

- `hypothesis`: remove the `DRAFT, prediction not approved:` prefix.
- `design.capacity_rps`: the calibration value (`rates` are fractions of it).
- `design.calibration_bundle`: the full calibration bundle hash.

Freeze it in the Lab. The budget estimate appears once the draft is saved; with the placeholder
capacity of 1 it is far too high. Commit the file, then run the notebook with
`SPEC = "lab/experiments/routing-main.json"`, the new hash and the new commit.

**Freeze before you run.** The Lab refuses a bundle whose run started before the freeze (5 min clock
tolerance).

### Splitting over sessions

Use `BLOCKS = "0-2"` then `"3-4"` with the same commit and spec, and import both bundles. No
verdict is given until all blocks are present. A difference in target, tokenizer, resolved
workload, KV size or GPU class between sessions makes the result `INVALID`.

## S6 eval experiment

Only an exploratory pilot has been run on a real model ([results](../results/real-pilot/README.md)).
`lab/experiments/eval-qwen.draft.json` is a **draft**: the
prediction (7B beats 3B on pass^12 by at least 10 points), temperature 0.7 and the zero
`max_skipped_tasks` rule are proposals, not approvals. The arms differ in size **and** in
quantization (AWQ), so the result cannot be attributed to size alone.

Before freezing:

- Run a small pilot and read the answers in the run inspector. The normalized grader has only been
  tested on hand-written phrasings. A grader change needs a new `grader_version` and spec.
- Commit the approved spec under a name without `.draft`.

### Run it

A bundle holds the whole design, so arms cannot be collected in separate sessions. For an arm
without an `endpoint`, the runner starts vLLM itself at the arm's `revision`, with the settings in
`spec.serving`, one arm after the other on GPU 0. It records the launch arguments and tokenizer
hash. The GPU must be idle. Only such a bundle can be `primary`.

- **Kaggle T4 x2:** `notebooks/kaggle/s6_eval.ipynb`.
- **Local (3B):** `python -m lab.runner run --spec <spec> --out <dir>` with vLLM installed, or start
  a job from the Lab API. The 7B arm needs a T4; a local run is a different experiment with its own
  two arms.
- **An already running server** (arm has `endpoint`): allowed, but the Lab cannot check what it
  served, so the bundle is `exploratory` and gives no verdict.

The server must accept `temperature` and, unless the arm sets `"send_seed": false`, `seed`. Whether
it honours the seed is not checked. A hosted API that needs a key takes `"api_key_env": "NAME_API_KEY"`
(HTTPS only; the key is read from that variable and never written to the spec). Example:
`lab/experiments/pilot-gemini.json`.

Import the zip in the Lab, then open **Result**. Each mark in the trial grid opens the run
inspector, which can diff two runs.

### Pipeline check without a model

```bash
python -m lab.runner run --spec lab/experiments/eval-qwen.draft.json --out /tmp/eval-stub \
  --target stub --allow-dirty --stub-q 0.8 0.95
```

The stub is a scripted model. Its bundle is exploratory and can never give a verdict.
