"""S3 acceptance: freeze, import, analysis, jobs and the API's security rules."""

from __future__ import annotations

import asyncio
import io
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lab.api import create_app, is_loopback
from lab.testdata import calibrate, free_port, routing_spec, synthetic_bundle, zipped

SPEC = routing_spec(blocks=5)


def client_for(data: Path, **kwargs) -> TestClient:
    return TestClient(create_app(data, **kwargs), base_url="http://127.0.0.1")


@pytest.fixture
def client(tmp_path: Path):
    with client_for(tmp_path / "data") as c:
        yield c


def frozen(client: TestClient, spec: dict) -> int:
    created = client.post("/api/experiments", json={"spec": spec}).json()
    assert client.post(f"/api/experiments/{created['id']}/freeze").status_code == 200
    return created["id"]


def upload(client: TestClient, data: bytes):
    return client.post("/api/bundles", content=data,
                       headers={"content-type": "application/zip"})


def test_freeze_is_idempotent_and_blocks_edits(client: TestClient, tmp_path: Path):
    bare = client.post("/api/experiments", json={"spec": SPEC}).json()
    refused = client.post(f"/api/experiments/{bare['id']}/freeze")
    assert refused.json()["error"]["code"] == "calibration_required"
    spec = calibrate(client, tmp_path, SPEC)
    exp = client.post("/api/experiments", json={"spec": routing_spec()}).json()
    url = f"/api/experiments/{exp['id']}"
    short = client.post(f"{url}/freeze")
    assert (short.status_code, short.json()["error"]["code"]) == (422, "invalid_spec")
    assert client.patch(url, json={"spec": spec}).status_code == 200

    first = client.post(f"{url}/freeze").json()
    assert client.post(f"{url}/freeze").json() == first
    assert first["budget"]["blocks"] == 5 and first["budget"]["requests"] > 0

    refused = client.patch(url, json={"spec": routing_spec(blocks=6)})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "frozen")
    with client.app.state.db.connect() as conn:
        for sql in ("UPDATE experiments SET spec_json='{}'",
                    "UPDATE experiments SET status='draft'", "DELETE FROM experiments"):
            with pytest.raises(sqlite3.IntegrityError, match="frozen"):
                conn.execute(sql)

    other = client.post("/api/experiments", json={"spec": spec}).json()
    again = client.post(f"/api/experiments/{other['id']}/freeze")
    assert (again.status_code, again.json()["error"]["code"]) == (409, "duplicate_spec")
    bad = client.post("/api/experiments", json={"spec": {**SPEC, "extra": 1}})
    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "invalid_spec")


def test_import_then_analysis(client: TestClient, tmp_path: Path):
    spec = calibrate(client, tmp_path, SPEC)
    exp = frozen(client, spec)
    data = zipped(synthetic_bundle(tmp_path / "a", spec, 30))

    first = upload(client, data)
    assert first.status_code == 201, first.text
    assert first.json()["class"] == "primary"
    again = upload(client, data)
    assert (again.status_code, again.json()) == (200, first.json())

    result = client.get(f"/api/experiments/{exp}/analysis").json()
    assert result["verdict"] == "CONFIRMED"
    assert client.get(f"/api/experiments/{exp}/analysis").json() == result

    dup = upload(client, zipped(synthetic_bundle(tmp_path / "b", spec, 5, blocks=range(1))))
    assert (dup.status_code, dup.json()["error"]["code"]) == (409, "block_conflict")


def test_pure_aa_is_inconclusive(client: TestClient, tmp_path: Path):
    spec = calibrate(client, tmp_path, SPEC)
    exp = frozen(client, spec)
    for part, blocks in enumerate((range(0, 2), range(2, 5))):  # one experiment, two sessions
        bundle = synthetic_bundle(tmp_path / str(part), spec, 0, blocks=blocks)
        assert upload(client, zipped(bundle)).status_code == 201

    result = client.get(f"/api/experiments/{exp}/analysis").json()

    assert result["verdict"] == "INCONCLUSIVE", result["validity"]
    assert result["validity"] == []


def test_import_rejects_what_it_cannot_trust(client: TestClient, tmp_path: Path):
    spec = calibrate(client, tmp_path, SPEC)
    frozen(client, spec)
    other = zipped(synthetic_bundle(tmp_path / "other", routing_spec(blocks=5, seed=99), 30))
    mismatch = upload(client, other)
    assert (mismatch.status_code, mismatch.json()["error"]["code"]) == (422, "spec_mismatch")

    final = synthetic_bundle(tmp_path / "good", spec, 30)
    (final / "cells.jsonl").write_text("{}\n")
    tampered = upload(client, zipped(final))
    assert (tampered.status_code, tampered.json()["error"]["code"]) == (422, "checksum_mismatch")

    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("../escape.txt", "x")
    slip = upload(client, evil.getvalue())
    assert (slip.status_code, slip.json()["error"]["code"]) == (422, "invalid_bundle")
    assert not list(tmp_path.rglob("escape.txt"))
    assert upload(client, b"not a zip").status_code == 422


def test_recorded_runs_are_read_from_the_bundle(client: TestClient, tmp_path: Path):
    from recorder import Recorder, Step

    async def record() -> None:
        rec = Recorder(tmp_path / "rec.db")
        await rec.commit_step(Step(
            tenant_id="t", run_id="r1", step=0, req_hash="h", req_body=b"{}", resp_status=200,
            resp_body=b"{}", is_stream=False, worker_id="worker-a", ttft_ms=1.0,
            completion_ms=2.0, prompt_tokens=1, completion_tokens=1, fault=None, outcome="ok",
            ts=1.0))
        rec.close()

    asyncio.run(record())
    spec = calibrate(client, tmp_path, SPEC)
    frozen(client, spec)
    bundle = synthetic_bundle(tmp_path / "a", spec, 0,
                              extra_files={"recorder.db": (tmp_path / "rec.db").read_bytes()})
    digest = upload(client, zipped(bundle)).json()["bundle_hash"]

    run = client.get(f"/api/bundles/{digest}/runs/r1").json()

    assert run["steps"][0]["worker_id"] == "worker-a" and run["has_more"] is False
    assert client.get(f"/api/bundles/{digest}/runs/nope").status_code == 404
    assert client.get("/api/bundles/..%2F../runs/r1").status_code == 404


def test_security_rules(tmp_path: Path):
    with client_for(tmp_path / "open") as c:
        assert c.get("/api/experiments", headers={"host": "evil.example"}).status_code == 403
        cross = c.post("/api/jobs/1/cancel", headers={"origin": "http://evil.example"})
        assert cross.status_code == 403
        down = c.get("/api/gateway/snapshot")
        assert (down.status_code, down.json()["error"]["code"]) == (502, "gateway_unavailable")
    with client_for(tmp_path / "closed", token="s3cret") as c:
        assert c.get("/api/experiments").status_code == 401
        assert c.post("/api/session", json={"token": "wrong"}).status_code == 401
        signed = c.post("/api/session", json={"token": "s3cret"})
        cookie = signed.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert c.get("/api/experiments").status_code == 200
    assert is_loopback("127.0.0.1") and not is_loopback("0.0.0.0")


def test_gateway_down_is_502(tmp_path: Path):
    url = f"http://127.0.0.1:{free_port()}"
    with client_for(tmp_path, gateway_url=url, gateway_key="k") as c:
        assert c.get("/api/gateway/snapshot").status_code == 502
        assert c.get("/api/gateway/events").status_code == 502


def _wait(client: TestClient, job_id: int, timeout_s: float = 150) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.5)
    raise AssertionError(f"job still running: {job}")


def test_job_runs_the_stub_and_imports_the_bundle(tmp_path: Path):
    """The stub-backed runner smoke CI runs (decision 11)."""
    ports = [str(free_port()) for _ in range(3)]
    args = ["--gateway-port", ports[0], "--replica-ports", ports[1], ports[2]]
    body = {"target": "stub", "allow_dirty": True}
    with client_for(tmp_path / "data", runner_args=args) as c:
        draft = c.post("/api/experiments", json={"spec": SPEC}).json()
        url = f"/api/experiments/{draft['id']}/jobs"
        key = {"Idempotency-Key": "k1"}
        assert c.post(url, json=body, headers=key).json()["error"]["code"] == "not_frozen"
        assert c.post(url, json=body).status_code == 422  # key is required
        exp = frozen(c, calibrate(c, tmp_path, SPEC))
        url = f"/api/experiments/{exp}/jobs"

        started = c.post(url, json={**body, "blocks": "0"}, headers=key)
        assert started.status_code == 201, started.text
        job_id = started.json()["id"]
        assert c.post(url, json=body, headers=key).json()["id"] == job_id
        busy = c.post(url, json=body, headers={"Idempotency-Key": "k2"})
        assert (busy.status_code, busy.json()["error"]["code"]) == (409, "resource_busy")

        job = _wait(c, job_id)
        assert job["status"] == "succeeded", (Path(job["out_dir"]) / "runner.log").read_text()
        events = c.get(f"/api/jobs/{job_id}/events").text
        assert '"cell_done"' in events and "event: end" in events
        (stored,) = c.get(f"/api/experiments/{exp}").json()["bundles"]
        assert stored["class"] == "exploratory"

        slow = c.post(url, json={**body, "blocks": "1"}, headers={"Idempotency-Key": "k3"})
        deadline = time.monotonic() + 60
        out = Path(slow.json()["out_dir"])
        while not (out / "progress.jsonl").is_file() and time.monotonic() < deadline:
            time.sleep(0.2)
        assert c.post(f"/api/jobs/{slow.json()['id']}/cancel").status_code == 202
        assert _wait(c, slow.json()["id"])["status"] == "cancelled"


def test_restart_abandons_a_dead_job_and_imports_a_finished_one(tmp_path: Path):
    data = tmp_path / "data"
    with client_for(data) as c:
        spec = calibrate(c, tmp_path, SPEC)
        exp = frozen(c, spec)
        jobs_dir = data / "jobs"
        synthetic_bundle(jobs_dir / "2", spec, 30)
        with c.app.state.db.connect() as conn:
            for job_id, resource in ((1, "x"), (2, "y")):
                (jobs_dir / str(job_id)).mkdir(parents=True, exist_ok=True)
                conn.execute(
                    "INSERT INTO jobs (id, experiment_id, resource, status, idempotency_key,"
                    " pid, out_dir, created_at) VALUES (?,?,?,'running',?,1,?,0)",
                    (job_id, exp, resource, f"k{job_id}", str(jobs_dir / str(job_id))))

    with client_for(data) as c:  # startup reconciles
        assert c.get("/api/jobs/1").json()["status"] == "abandoned"
        assert c.get("/api/jobs/2").json()["status"] == "succeeded"
        assert len(c.get(f"/api/experiments/{exp}").json()["bundles"]) == 1
