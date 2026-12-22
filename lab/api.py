"""Lab API: experiments, freeze, jobs, bundle import, analysis. It never measures anything.

    python -m lab.api --data-dir lab-data
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "platform/recorder"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from recorder import _SUMMARY_COLS  # noqa: E402 - same step shape as the gateway's run API

from lab import schemas  # noqa: E402
from lab import analyze_eval  # noqa: E402
from lab.analyze import ANALYSIS_VERSION, expected_cells  # noqa: E402
from lab.analyze import analyze as analyze_rows  # noqa: E402
from lab.capacity import reference_problem  # noqa: E402
from lab.db import Database  # noqa: E402
from lab.importer import MAX_ZIP_BYTES, ImportRejected, import_bundle  # noqa: E402
from lab.jobs import JobError, Jobs  # noqa: E402
from lab.spec import (  # noqa: E402
    RoutingSpec,
    canonical,
    eval_problems,
    parse_spec,
    spec_hash,
)

COOKIE = "atlas_lab_session"
MIN_BLOCKS = 5
UI_DIST = ROOT / "lab" / "ui" / "dist"
ENVIRONMENT_KEYS = tuple(schemas.Environment.model_fields)
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def _error(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "details": details}}, status)


class SpecBody(BaseModel):
    spec: dict[str, Any]


class SessionBody(BaseModel):
    token: str


class JobBody(BaseModel):
    target: Literal["local", "stub"] = "local"
    blocks: str | None = None
    allow_dirty: bool = False


def is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _spec(raw: dict[str, Any]):
    try:
        return parse_spec(raw)
    except ValidationError as exc:
        raise ApiError(422, "invalid_spec", "spec failed validation",
                       exc.errors(include_url=False, include_context=False,
                                  include_input=False)) from exc


MAX_CONTENT_CHARS = 4000


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value)
    return text[:MAX_CONTENT_CHARS]


def step_content(req_body: bytes, resp_body: bytes) -> dict[str, Any]:
    """What the model said, and the tool results it had just been given. Bundle bytes are
    untrusted and may be a deliberately broken response (injected fault)."""
    out: dict[str, Any] = {"message": None, "error": None, "tool_results": []}
    try:
        for message in reversed(json.loads(req_body)["messages"]):
            if message.get("role") != "tool":
                break
            out["tool_results"].insert(0, _text(message.get("content")) or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    try:
        reply = json.loads(resp_body)["choices"][0]["message"]
        out["message"] = {
            "content": _text(reply.get("content")),
            "tool_calls": [{"name": _text(c["function"]["name"]) or "",
                            "arguments": _text(c["function"]["arguments"]) or ""}
                           for c in reply.get("tool_calls") or []],
        }
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        out["error"] = resp_body[:MAX_CONTENT_CHARS].decode("utf-8", "replace")
    return out


def budget(spec: RoutingSpec) -> dict[str, Any]:
    """Load time only: model downloads and server start-up are extra."""
    d = spec.design
    seconds, requests = 0.0, 0
    for _, rate, _, _ in expected_cells(spec):
        warmup = round(rate * d.capacity_rps * d.warmup_s)
        requests += d.requests_per_cell + warmup
        seconds += d.warmup_s + d.requests_per_cell / (rate * d.capacity_rps)
    return {"cells_per_block": len(expected_cells(spec)), "blocks": d.blocks,
            "requests": requests * d.blocks, "load_seconds": round(seconds * d.blocks, 1)}


def _docs(model: type[BaseModel], status: int = 200) -> dict[int | str, dict[str, Any]]:
    """Declare a response in OpenAPI without filtering or revalidating what the handler returns."""
    return {status: {"model": model}}


def create_app(
    data_dir: Path,
    *,
    token: str | None = None,
    gateway_url: str | None = None,
    gateway_key: str | None = None,
    runner_args: list[str] | None = None,
    ui_dir: Path = UI_DIST,
) -> FastAPI:
    data_dir = data_dir.resolve()
    db = Database(data_dir / "lab.db")
    artifacts = data_dir / "artifacts"
    jobs = Jobs(db, data_dir, runner_args)
    sessions: set[str] = set()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        await run_in_threadpool(jobs.reconcile)
        yield

    app = FastAPI(title="Atlas Lab", version="1", lifespan=lifespan)
    app.state.db, app.state.jobs = db, jobs

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = urlsplit(f"//{request.headers.get('host', '')}").hostname or ""
        # Without a token only loopback names are served, which defeats DNS rebinding.
        if not token and host not in LOOPBACK_NAMES:
            return _error(403, "forbidden_host", "host is not allowed without a token")
        origin = request.headers.get("origin")
        if (request.method not in ("GET", "HEAD") and origin
                and urlsplit(origin).netloc != request.headers.get("host")):
            return _error(403, "forbidden_origin", "cross-origin request refused")
        path = request.url.path
        if (token and path.startswith("/api/") and path != "/api/session"
                and request.cookies.get(COOKIE) not in sessions):
            return _error(401, "unauthorized", "sign in at POST /api/session")
        return await call_next(request)

    @app.exception_handler(ApiError)
    @app.exception_handler(JobError)
    @app.exception_handler(ImportRejected)
    async def known_error(_: Request, exc: Any):
        return _error(exc.status, exc.code, exc.message, getattr(exc, "details", None))

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError):
        details = [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]
        return _error(422, "invalid_request", "request failed validation", details)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException):
        return _error(exc.status_code, "http_error", str(exc.detail))

    @app.post("/api/session")
    def session(body: SessionBody, response: Response):
        if not token or not hmac.compare_digest(body.token.encode(), token.encode()):
            raise ApiError(401, "unauthorized", "wrong token")
        sid = secrets.token_urlsafe(32)
        sessions.add(sid)
        response.set_cookie(COOKIE, sid, httponly=True, samesite="strict")
        return {"ok": True}

    def experiment(experiment_id: int) -> sqlite3.Row:
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM experiments WHERE id=?",
                               (experiment_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "experiment not found")
        return row

    def public(row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], "kind": row["kind"], "status": row["status"],
                "spec": json.loads(row["spec_json"]), "spec_hash": row["spec_hash"],
                "created_at": row["created_at"], "frozen_at": row["frozen_at"]}

    @app.post("/api/experiments", status_code=201, responses=_docs(schemas.Experiment, 201))
    def create_experiment(body: SpecBody):
        spec = _spec(body.spec)
        with db.transaction() as conn:
            new = conn.execute(
                "INSERT INTO experiments (kind, spec_json, created_at) VALUES (?,?,?)",
                (spec.kind, canonical(spec), time.time())).lastrowid
        return public(experiment(new))

    @app.get("/api/experiments", responses=_docs(schemas.ExperimentList))
    def list_experiments():
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM experiments ORDER BY id DESC").fetchall()
        return {"experiments": [public(r) for r in rows]}

    @app.get("/api/experiments/{experiment_id}", responses=_docs(schemas.ExperimentDetail))
    def get_experiment(experiment_id: int):
        out = public(experiment(experiment_id))
        with db.connect() as conn:
            out["jobs"] = [dict(r) for r in conn.execute(
                "SELECT * FROM jobs WHERE experiment_id=? ORDER BY id", (experiment_id,))]
            out["bundles"] = []
            for b in conn.execute(
                    "SELECT hash, class, imported_at, manifest_json FROM bundles"
                    " WHERE experiment_id=? ORDER BY imported_at", (experiment_id,)):
                manifest = json.loads(b["manifest_json"])
                out["bundles"].append({
                    "hash": b["hash"], "class": b["class"], "imported_at": b["imported_at"],
                    "environment": {k: manifest.get(k) for k in ENVIRONMENT_KEYS}})
        out["budget"] = (budget(_spec(out["spec"])) if out["kind"] == "routing" else None)
        return out

    @app.patch("/api/experiments/{experiment_id}", responses=_docs(schemas.Experiment))
    def patch_experiment(experiment_id: int, body: SpecBody):
        spec = _spec(body.spec)
        with db.transaction() as conn:
            changed = conn.execute(
                "UPDATE experiments SET spec_json=?, kind=? WHERE id=? AND status='draft'",
                (canonical(spec), spec.kind, experiment_id)).rowcount
        row = experiment(experiment_id)  # 404 before 409
        if not changed:
            raise ApiError(409, "frozen", "a frozen experiment cannot be edited")
        return public(row)

    @app.post("/api/experiments/{experiment_id}/freeze", responses=_docs(schemas.FreezeResult))
    def freeze(experiment_id: int):
        with db.transaction() as conn:
            row = conn.execute("SELECT * FROM experiments WHERE id=?",
                               (experiment_id,)).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "experiment not found")
            spec = _spec(json.loads(row["spec_json"]))
            digest = row["spec_hash"]
            if row["status"] == "draft":
                digest = spec_hash(spec)
                if isinstance(spec, RoutingSpec):
                    if spec.design.blocks < MIN_BLOCKS:
                        raise ApiError(422, "invalid_spec",
                                       f"design.blocks must be at least {MIN_BLOCKS}")
                    ref = spec.design.calibration_bundle
                    if ref:
                        cal = conn.execute("SELECT hash, class FROM bundles WHERE hash=?",
                                           (ref,)).fetchone()
                        if cal is None:
                            raise ApiError(422, "unknown_calibration_bundle",
                                           "import the calibration bundle before freezing")
                        if why := reference_problem(spec, artifacts / cal["hash"], cal["class"]):
                            raise ApiError(422, "invalid_calibration_bundle", why)
                    elif any(a.strategy != "round_robin" for a in spec.design.arms):
                        raise ApiError(422, "calibration_required",
                                       "only a round-robin calibration may omit "
                                       "design.calibration_bundle")
                elif problems := eval_problems(spec):
                    raise ApiError(422, "invalid_spec", "; ".join(problems))
                other = conn.execute("SELECT id FROM experiments WHERE spec_hash=?",
                                     (digest,)).fetchone()
                if other:
                    raise ApiError(409, "duplicate_spec", "this spec is already frozen",
                                   {"experiment_id": other["id"]})
                conn.execute(
                    "UPDATE experiments SET status='frozen', spec_hash=?, frozen_at=? WHERE id=?",
                    (digest, time.time(), experiment_id))
        return {"spec_hash": digest,
                "budget": budget(spec) if isinstance(spec, RoutingSpec) else None}

    @app.post("/api/experiments/{experiment_id}/jobs", status_code=201)
    def start_job(experiment_id: int, body: JobBody, response: Response,
                  idempotency_key: str = Header(min_length=1, max_length=200)):
        if body.blocks and not re.fullmatch(r"\d{1,3}(-\d{1,3})?", body.blocks):
            raise ApiError(422, "invalid_request", "blocks must look like 0-4")
        status, job = jobs.start(experiment_id, idempotency_key, body.target, body.blocks,
                                 body.allow_dirty)
        response.status_code = status
        return job

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: int):
        return jobs.get(job_id)

    @app.post("/api/jobs/{job_id}/cancel", status_code=202)
    def cancel_job(job_id: int):
        return jobs.cancel(job_id)

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: int):
        job = await run_in_threadpool(jobs.get, job_id)

        async def feed():
            offset, current = 0, job
            while True:
                current = await run_in_threadpool(jobs.get, job_id)
                path = Path(current["out_dir"] or data_dir) / "progress.jsonl"
                if path.is_file():
                    with path.open("rb") as handle:
                        handle.seek(offset)
                        chunk = handle.read()
                    complete = chunk[: chunk.rfind(b"\n") + 1]  # never emit half a line
                    offset += len(complete)
                    for line in complete.decode("utf-8", "replace").splitlines():
                        yield f"data: {line}\n\n"
                if current["status"] != "running":
                    yield f"event: end\ndata: {json.dumps({'status': current['status']})}\n\n"
                    return
                await asyncio.sleep(0.5)
                yield ": ping\n\n"

        return StreamingResponse(feed(), media_type="text/event-stream")

    @app.post("/api/bundles", responses={**_docs(schemas.ImportResult), **_docs(schemas.ImportResult, 201)})
    async def upload_bundle(request: Request):
        with tempfile.TemporaryDirectory(prefix="upload-", dir=data_dir) as tmp:
            path, size = Path(tmp) / "bundle.zip", 0
            with path.open("wb") as sink:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_ZIP_BYTES:
                        raise ApiError(413, "too_large", "bundle zip exceeds the size cap")
                    sink.write(chunk)
            status, info = await run_in_threadpool(import_bundle, db, artifacts, path)
        return JSONResponse(info, status)

    @app.get("/api/experiments/{experiment_id}/analysis",
             responses={200: {"model": schemas.Analysis | schemas.EvalAnalysis}})
    def get_analysis(experiment_id: int):
        row = experiment(experiment_id)
        if row["status"] == "draft":
            raise ApiError(409, "not_frozen", "a draft has no analysis")
        evals = row["kind"] == "eval"
        version = analyze_eval.ANALYSIS_VERSION if evals else ANALYSIS_VERSION
        with db.connect() as conn:
            conn.execute("BEGIN")  # one snapshot, even if an import lands meanwhile
            stored = conn.execute("SELECT hash, class, manifest_json FROM bundles"
                                  " WHERE experiment_id=? ORDER BY hash",
                                  (experiment_id,)).fetchall()
            inputs = hashlib.sha256(",".join(b["hash"] for b in stored).encode()).hexdigest()
            cached = conn.execute(
                "SELECT result_json FROM analyses WHERE experiment_id=? AND inputs_hash=?"
                " AND analysis_version=?",
                (experiment_id, inputs, version)).fetchone()
            if cached:
                return json.loads(cached["result_json"])
            rows: dict[str, list] = {
                "bundles": [{"hash": b["hash"], "class": b["class"],
                             "manifest": json.loads(b["manifest_json"])} for b in stored],
                "cells": [], "requests": [], "trials": [],
            }
            for b in stored:
                for r in conn.execute("SELECT * FROM eval_trials WHERE bundle_hash=?",
                                      (b["hash"],)):
                    rows["trials"].append({
                        **dict(r), "bundle": b["hash"], "tags": json.loads(r["tags"]),
                        "scored": bool(r["scored"]),
                        **{key: None if r[key] is None else bool(r[key])
                           for key in ("passed_strict", "passed_normalized")}})
            for table in ("cells", "requests"):
                for b in stored:
                    rows[table] += [
                        {**json.loads(r["data_json"]), "bundle": b["hash"]} for r in conn.execute(
                            f"SELECT data_json FROM {table} WHERE bundle_hash=?", (b["hash"],))]
        analyzer = analyze_eval.analyze if evals else analyze_rows
        result = analyzer(parse_spec(json.loads(row["spec_json"])), rows)
        with db.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO analyses VALUES (?,?,?,?,?)",
                         (experiment_id, inputs, version, json.dumps(result),
                          time.time()))
        return result

    @app.get("/api/bundles/{digest}/runs/{run_id:path}", responses=_docs(schemas.Run))
    def get_run(digest: str, run_id: str, limit: int = Query(50, ge=0, le=500),
                after_step: int = Query(-1, ge=-1), content: bool = Query(False)):
        with db.connect() as conn:
            known = conn.execute("SELECT hash FROM bundles WHERE hash=?", (digest,)).fetchone()
        path = artifacts / known["hash"] / "recorder.db" if known else None
        if path is None or not path.is_file():
            raise ApiError(404, "not_found", "bundle has no recorded runs")
        try:
            with contextlib.closing(
                sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
            ) as rec:
                rec.execute("PRAGMA trusted_schema=OFF")
                run = rec.execute("SELECT tenant_id, status, created_at FROM runs WHERE run_id=?"
                                  " ORDER BY tenant_id LIMIT 1", (run_id,)).fetchone()
                if run is None:
                    raise ApiError(404, "not_found", "run not found")
                columns = _SUMMARY_COLS + (["req_body", "resp_body"] if content else [])
                found = rec.execute(
                    f"SELECT {', '.join(columns)} FROM steps WHERE tenant_id=? AND run_id=?"
                    " AND step > ? ORDER BY step LIMIT ?",
                    (run[0], run_id, after_step, limit + 1)).fetchall()
        except sqlite3.DatabaseError as exc:
            raise ApiError(422, "invalid_recorder_db", str(exc)) from exc
        steps = [dict(zip(columns, r)) for r in found[:limit]]
        for step in steps:
            step["is_stream"] = bool(step["is_stream"])
            if content:
                step.update(step_content(bytes(step.pop("req_body")),
                                         bytes(step.pop("resp_body"))))
        return {"run_id": run_id, "status": run[1], "created_at": run[2], "steps": steps,
                "has_more": len(found) > limit,
                "next_step": steps[-1]["step"] if steps else after_step}

    async def gateway(path: str, params: dict[str, Any], stream: bool) -> Response:
        if not gateway_url or not gateway_key:
            raise ApiError(502, "gateway_unavailable", "ATLAS_GATEWAY_URL/KEY are not set")
        client = httpx.AsyncClient(
            base_url=gateway_url, trust_env=False,
            timeout=httpx.Timeout(10, read=None if stream else 10))
        try:
            upstream = await client.send(
                client.build_request("GET", path, params=params,
                                     headers={"Authorization": f"Bearer {gateway_key}"}),
                stream=True)
            upstream.raise_for_status()
            if not stream:
                body = await upstream.aread()
                await client.aclose()
                return Response(body, media_type="application/json")
        except httpx.HTTPError as exc:
            await client.aclose()
            raise ApiError(502, "gateway_unavailable", type(exc).__name__) from exc

        async def relay():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await client.aclose()

        return StreamingResponse(relay(), media_type="text/event-stream")

    @app.get("/api/gateway/snapshot", responses=_docs(schemas.GatewaySnapshot))
    async def gateway_snapshot(limit: int = Query(50, ge=1, le=500),
                               after: int = Query(0, ge=0)):
        return await gateway("/atlas/snapshot", {"limit": limit, "after": after}, stream=False)

    @app.get("/api/gateway/events")
    async def gateway_events(after: int = Query(0, ge=0), catchup_only: bool = Query(False)):
        params = {"after": after, "catchup_only": str(catchup_only).lower()}
        return await gateway("/atlas/events", params, stream=True)

    if ui_dir.is_dir():  # last, so /api routes win; the bundle holds no secrets
        app.mount("/", StaticFiles(directory=ui_dir, html=True), name="ui")

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8400)
    parser.add_argument("--data-dir", type=Path, default=Path("lab-data"))
    parser.add_argument("--openapi", action="store_true", help="print the API schema and exit")
    args = parser.parse_args()
    if args.openapi:
        with tempfile.TemporaryDirectory() as tmp:
            print(json.dumps(create_app(Path(tmp)).openapi()))
        return 0
    token = os.environ.get("ATLAS_LAB_TOKEN") or None
    if not token and not is_loopback(args.host):
        print("refusing a non-loopback bind without ATLAS_LAB_TOKEN", file=sys.stderr)
        return 2
    app = create_app(args.data_dir, token=token,
                     gateway_url=os.environ.get("ATLAS_GATEWAY_URL", "http://127.0.0.1:8000"),
                     gateway_key=os.environ.get("ATLAS_GATEWAY_KEY"))
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
