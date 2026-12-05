# Demo

Canonical file: [atlas-demo.mp4](atlas-demo.mp4).

The recording shows the live dashboard request path: worker and cache signals, route reason, sticky affinity, and the load-gate break. It is a product demo, not a benchmark.

Re-record with the static dashboard running at `/dashboard/` and the gateway on `:8080`:

```powershell
python atlas_cli.py gateway
```

Open `http://127.0.0.1:8080/dashboard/`, start a screen recording, then run:

```powershell
python benchmarks/demo_load.py
```

The demo load script drives the request path shown in the video. Use synthetic data only.
