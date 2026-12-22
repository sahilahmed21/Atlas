"""Verdict rules on synthetic evidence, through the same bundle files the runner writes."""

from __future__ import annotations

from pathlib import Path

import pytest

from lab import bundle
from lab.analyze import analyze
from lab.spec import parse_spec
from lab.testdata import routing_spec, synthetic_bundle

SPEC = routing_spec(blocks=5)


def rows(path: Path, kind: str = "primary") -> dict:
    import json

    manifest = json.loads((path / "manifest.json").read_text())
    return {
        "bundles": [{"hash": path.name, "class": kind, "manifest": manifest}],
        **{name: [{**r, "bundle": path.name} for r in bundle.read_jsonl(path / f"{name}.jsonl")]
           for name in ("cells", "requests")},
    }


def verdict(tmp_path: Path, effect: float, **kwargs) -> str:
    path = synthetic_bundle(tmp_path, SPEC, effect, **kwargs)
    return analyze(parse_spec(SPEC), rows(path))["verdict"]


@pytest.mark.parametrize(
    ("effect", "expected"),
    [(30, "CONFIRMED"), (0, "INCONCLUSIVE"), (-30, "REFUTED"), (8, "REFUTED")],
)
def test_effect_decides_the_verdict(tmp_path: Path, effect: float, expected: str):
    assert verdict(tmp_path, effect) == expected


def test_partial_design_and_exploratory_evidence_never_decide(tmp_path: Path):
    spec = parse_spec(SPEC)
    assert verdict(tmp_path / "partial", 30, blocks=range(4)) == "INCONCLUSIVE"
    path = synthetic_bundle(tmp_path / "shared", SPEC, 30)
    result = analyze(spec, rows(path, "exploratory"))
    assert result["verdict"] == "INCONCLUSIVE"
    assert result["validity"][0]["problem"] == "no_primary_blocks"


def test_failed_requests_and_unverified_reset_invalidate(tmp_path: Path):
    spec = parse_spec(SPEC)
    data = rows(synthetic_bundle(tmp_path, SPEC, 30))
    data["requests"][0]["ok"] = False
    result = analyze(spec, data)
    assert result["verdict"] == "INVALID"
    assert result["validity"][0]["problem"].startswith("error_pct")


def test_analysis_is_deterministic(tmp_path: Path):
    data = rows(synthetic_bundle(tmp_path, SPEC, 12, noise=0.1))
    assert analyze(parse_spec(SPEC), data) == analyze(parse_spec(SPEC), data)
