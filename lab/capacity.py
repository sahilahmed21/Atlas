"""Apply the calibration experiment's capacity rule to its bundle(s).

    python -m lab.capacity bundle-<hash> [bundle-<hash> ...]

The rule is written in lab/experiments/calibration.json and must not be changed after a run.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # runnable as a script, like the other Lab entrypoints
    sys.path.insert(0, str(ROOT))

from lab import bundle  # noqa: E402
from lab.analyze import cell_problems, cell_summary  # noqa: E402
from lab.spec import parse_spec  # noqa: E402

MAX_P95_GROWTH = 5.0


def capacity(dirs: list[Path]) -> tuple[list[dict], float | None]:
    by_rate: dict[float, list[dict]] = defaultdict(list)
    for root in dirs:
        bundle.verify(root)
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        spec = parse_spec(manifest["spec"])
        scale = spec.design.capacity_rps
        requests = defaultdict(list)
        for row in bundle.read_jsonl(root / "requests.jsonl"):
            requests[(row["block"], row["cell"])].append(row)
        for cell in bundle.read_jsonl(root / "cells.jsonl"):
            summary = cell_summary(cell, requests[(cell["block"], cell["cell"])])
            summary["invalid"] = bool(cell_problems(spec, cell, summary))
            by_rate[cell["rate"] * scale].append(summary)
    table = []
    for rate, cells in sorted(by_rate.items()):
        p95 = [c["p95_ttft_ms"] for c in cells if c["p95_ttft_ms"] is not None]
        table.append({"rps": rate, "cells": len(cells), "errors": sum(c["errors"] for c in cells),
                      "invalid_cells": sum(c["invalid"] for c in cells),
                      "median_p95_ttft_ms": median(p95) if p95 else None})
    best, base = None, table[0]["median_p95_ttft_ms"] if table else None
    for row in table:
        p95 = row["median_p95_ttft_ms"]
        if row["errors"] or row["invalid_cells"] or p95 is None or base is None or p95 > MAX_P95_GROWTH * base:
            break
        best = row["rps"]
    return table, best


def reference_problem(spec, root: Path, bundle_class: str) -> str | None:
    """Why `root` cannot back spec.design.capacity_rps, or None when it does."""
    cal = parse_spec(json.loads((root / "manifest.json").read_text(encoding="utf-8"))["spec"])
    if cal.kind != "routing" or any(a.strategy != "round_robin" for a in cal.design.arms):
        return "not a round-robin calibration run"
    if bundle_class != "primary":
        return "the calibration bundle is exploratory"
    shape = ("kv_blocks_per_replica", "prefix_tokens", "suffix_tokens", "output_tokens",
             "prefixes_kv_multiple")
    if cal.environment != spec.environment or any(
            getattr(cal.design, k) != getattr(spec.design, k) for k in shape):
        return "environment or request shape differs from this experiment"
    table, best = capacity([root])
    if best is None or best == table[-1]["rps"]:
        return "the calibration never found the capacity limit"
    if abs(best - spec.design.capacity_rps) > 1e-9:
        return f"calibration gives capacity_rps={best:g}, not {spec.design.capacity_rps:g}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", type=Path, nargs="+", help="finished calibration bundle dirs")
    table, best = capacity(parser.parse_args(argv).bundles)
    for row in table:
        print(json.dumps(row))
    if best is None:
        print("capacity: NONE (the lowest rate already fails the rule)")
        return 1
    if best == table[-1]["rps"]:
        print(f"capacity: NOT REACHED (highest swept rate {best:g} rps passes; extend the sweep)")
        return 1
    print(f"capacity_rps: {best:g}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
