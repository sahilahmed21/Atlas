"""CI smoke: every script starts in a clean interpreter (pytest's import paths hide crashes)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Not installed by CI; a script that needs one is skipped there, any other import error fails.
HEAVY = {"torch", "transformers", "matplotlib", "vllm"}
ENTRYPOINTS = sorted(
    path.relative_to(ROOT).as_posix()
    for path in ROOT.rglob("*.py")
    if not any(part.startswith(".") for part in path.relative_to(ROOT).parts)
    and path.relative_to(ROOT).parts[0] not in {"brag-output", "models"}
    and re.search(r"^if __name__ == .__main__.:", path.read_text(encoding="utf-8"), re.M)
)


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args], cwd=cwd, capture_output=True, text=True, timeout=120
    )


@pytest.mark.parametrize("script", ENTRYPOINTS)
def test_help_exits_zero(script: str, tmp_path: Path):
    res = _run(str(ROOT / script), "--help", cwd=tmp_path)

    missing = re.search(r"No module named '(\w+)", res.stderr)
    if missing and missing.group(1) in HEAVY:
        pytest.skip(f"{missing.group(1)} not installed")
    assert res.returncode == 0, res.stderr
    assert res.stdout.startswith("usage:"), res.stdout[:500]


def test_routing_matrix_cli_runs_end_to_end(tmp_path: Path):
    out = tmp_path / "matrix.csv"
    res = _run(
        str(ROOT / "benchmarks/run_routing_matrix.py"),
        "--patterns", "high_reuse", "--n", "4", "--out", str(out),
        cwd=tmp_path,
    )

    assert res.returncode == 0, res.stderr
    assert out.is_file()
