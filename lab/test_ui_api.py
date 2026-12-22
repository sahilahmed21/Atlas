"""S4/S5: the declared response shapes match reality, the UI is served, the specs are usable."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from lab import bundle, schemas
from lab.api import create_app
from lab.capacity import capacity
from lab.spec import parse_spec
from lab.testdata import calibrate, routing_spec, synthetic_bundle, zipped

SPECS = Path(__file__).parent / "experiments"


def client_for(tmp_path: Path, **kwargs) -> TestClient:
    return TestClient(create_app(tmp_path / "data", **kwargs), base_url="http://127.0.0.1")


def test_responses_match_the_schemas_the_ui_is_typed_from(tmp_path: Path):
    spec = routing_spec(blocks=5)
    with client_for(tmp_path) as c:
        spec = calibrate(c, tmp_path, spec)
        created = c.post("/api/experiments", json={"spec": spec}).json()
        schemas.Experiment.model_validate(created)
        url = f"/api/experiments/{created['id']}"
        schemas.FreezeResult.model_validate(c.post(f"{url}/freeze").json())
        data = zipped(synthetic_bundle(tmp_path / "a", spec, 30))
        imported = c.post("/api/bundles", content=data).json()
        schemas.ImportResult.model_validate(imported)
        detail = c.get(url).json()
        schemas.ExperimentDetail.model_validate(detail)
        schemas.ExperimentList.model_validate(c.get("/api/experiments").json())
        schemas.Analysis.model_validate(c.get(f"{url}/analysis").json())
    assert detail["budget"]["blocks"] == 5
    assert detail["bundles"][0]["environment"]["gpus"] == ["T4", "T4"]


def test_the_built_ui_is_served_without_hiding_the_api(tmp_path: Path):
    ui = tmp_path / "dist"
    ui.mkdir()
    (ui / "index.html").write_text("<title>Atlas Lab</title>")
    with client_for(tmp_path, ui_dir=ui, token="s3cret") as c:
        assert "Atlas Lab" in c.get("/").text  # the page loads so that it can ask for the token
        assert c.get("/api/experiments").status_code == 401
    with client_for(tmp_path, ui_dir=ui) as c:
        assert c.get("/", headers={"host": "evil.example"}).status_code == 403


def _load(name: str) -> dict:
    return json.loads((SPECS / name).read_text(encoding="utf-8"))


def test_the_draft_main_spec_cannot_be_frozen_by_accident(tmp_path: Path):
    draft = _load("routing-main.draft.json")
    assert draft["hypothesis"].startswith("DRAFT")
    with client_for(tmp_path) as c:
        ids = [c.post("/api/experiments", json={"spec": s}).json()["id"]
               for s in (draft, _load("calibration.json"))]
        refused = c.post(f"/api/experiments/{ids[0]}/freeze")
        assert refused.json()["error"]["code"] == "unknown_calibration_bundle"
        assert c.post(f"/api/experiments/{ids[1]}/freeze").status_code == 200
        draft["design"]["calibration_bundle"] = None  # deleting the placeholder is no way round
        bare = c.post("/api/experiments", json={"spec": draft}).json()["id"]
        refused = c.post(f"/api/experiments/{bare}/freeze")
        assert refused.json()["error"]["code"] == "calibration_required"


def test_capacity_rule(tmp_path: Path):
    spec = routing_spec(rates=[1.0, 2.0, 4.0], blocks=1)
    final = synthetic_bundle(tmp_path / "a", spec)
    rows = bundle.read_jsonl(final / "requests.jsonl")
    for row in rows:
        if "|4|" in row["cell"]:
            row["ttft_ms"] *= 10  # saturated
    # rewrite as a fresh bundle, because capacity() verifies checksums
    tmp = tmp_path / "bundle.tmp-x"
    tmp.mkdir()
    for name in ("manifest.json", "cells.jsonl"):
        (tmp / name).write_bytes((final / name).read_bytes())
    bundle.append_jsonl(tmp / "requests.jsonl", rows)

    table, best = capacity([bundle.finalize(tmp)])

    assert [r["rps"] for r in table] == [20, 40, 80]  # spec capacity_rps is 20
    assert best == 40
    assert parse_spec(_load("calibration.json")).design.capacity_rps == 1
