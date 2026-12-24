# Real-model pilot (2026-12-24)

12 SQL tasks x 12 trials x 2 hosted models, `temperature=0.7`, through the Atlas gateway in record
mode. Spec: [`lab/experiments/pilot-gemini.json`](../../lab/experiments/pilot-gemini.json). Evidence:
[`bundle/`](bundle). The bundle is **exploratory**: the server was not launched by the runner, the
working tree was dirty, and Gemini rejects `seed`. It gives no verdict.

| Model | Trials scored | Passed | Tasks |
| --- | ---: | ---: | ---: |
| gemini-3.1-flash-lite | 144 | 144 | 12/12 |
| gemini-3.5-flash-lite | 144 | 144 | 12/12 |

Every task passed every trial, so `pass^k` is 1.0 for both and these tasks cannot separate the two
models or exercise the regression gate. They are too easy for this purpose.

## Replay of the real recordings

```bash
python evals/replay_bundle.py results/real-pilot/bundle/recorder.db
```

800 recorded steps across 289 runs: **800 replayed byte-identical with 0 model calls**
([`replay.json`](replay.json)). 591 are model responses; 209 are recorded upstream errors
(mostly `429`), which replay the same way. No streaming responses are in this set.
