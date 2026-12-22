"""Local runner jobs: one per resource, idempotent start, restart-safe reconciliation."""

from __future__ import annotations

import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from lab.db import Database
from lab.importer import ImportRejected, import_bundle
from lab.locks import is_locked

log = logging.getLogger("atlas.lab")
ROOT = Path(__file__).resolve().parents[1]
RESOURCE = "gpu"  # one local GPU host
CANCEL_GRACE_S = 30


class JobError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _kill_tree(pid: int) -> None:
    """Hard kill the runner and the servers it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)  # the runner leads its own session
        except ProcessLookupError:
            pass


def _events(path: Path) -> list[dict[str, Any]]:
    """Progress lines; a runner killed mid-write leaves a torn last line, which is skipped."""
    out = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                log.warning("skipping unreadable progress line in %s", path)
    return out


class Jobs:
    def __init__(self, db: Database, data_dir: Path, runner_args: list[str] | None = None) -> None:
        self.db = db
        self.data_dir = data_dir
        self.runner_args = runner_args or []
        self._procs: dict[int, subprocess.Popen] = {}

    def get(self, job_id: int) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise JobError(404, "not_found", "job not found")
        return dict(row)

    def start(self, experiment_id: int, key: str, target: str, blocks: str | None,
              allow_dirty: bool) -> tuple[int, dict[str, Any]]:
        try:
            with self.db.transaction() as conn:
                old = conn.execute("SELECT * FROM jobs WHERE idempotency_key=?", (key,)).fetchone()
                if old:
                    if old["experiment_id"] != experiment_id:
                        raise JobError(409, "idempotency_conflict",
                                       "Idempotency-Key was used for another experiment")
                    return 200, dict(old)
                exp = conn.execute("SELECT * FROM experiments WHERE id=?",
                                   (experiment_id,)).fetchone()
                if exp is None:
                    raise JobError(404, "not_found", "experiment not found")
                if exp["status"] != "frozen":
                    raise JobError(409, "not_frozen", "freeze the experiment before running it")
                if exp["kind"] == "eval" and blocks:
                    raise JobError(422, "invalid_request", "eval jobs have no blocks")
                job_id = conn.execute(
                    "INSERT INTO jobs (experiment_id, resource, status, idempotency_key,"
                    " created_at) VALUES (?,?,'running',?,?)",
                    (experiment_id, RESOURCE, key, time.time())).lastrowid
        except sqlite3.IntegrityError as exc:  # the partial unique index
            raise JobError(409, "resource_busy", "another job is running") from exc
        out = self.data_dir / "jobs" / str(job_id)
        try:
            out.mkdir(parents=True)
            (out / "spec.json").write_text(exp["spec_json"], encoding="utf-8")
            cmd = [sys.executable, "-m", "lab.runner", "run", "--spec", str(out / "spec.json"),
                   "--out", str(out), "--target", target, *self.runner_args]
            if blocks:
                cmd += ["--blocks", blocks]
            if allow_dirty:
                cmd.append("--allow-dirty")
            group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                     else {"start_new_session": True})
            with (out / "runner.log").open("w", encoding="utf-8") as sink:
                proc = subprocess.Popen(cmd, cwd=ROOT, stdout=sink, stderr=subprocess.STDOUT,
                                        **group)
        except OSError as exc:
            self._finish(job_id, "failed", f"cannot start runner: {exc}")
            return 201, self.get(job_id)
        self._procs[job_id] = proc
        with self.db.connect() as conn:
            conn.execute("UPDATE jobs SET pid=?, out_dir=? WHERE id=?",
                         (proc.pid, str(out), job_id))
        self._watch(job_id)
        return 201, self.get(job_id)

    def cancel(self, job_id: int) -> dict[str, Any]:
        job = self.get(job_id)
        if job["status"] != "running" or not job["pid"]:
            return job  # cancelling a finished job is a no-op
        out = Path(job["out_dir"])
        if not is_locked(out / "runner.lock") and job_id not in self._procs:
            return job  # already exited: the pid may belong to someone else now
        (out / "cancel").touch()
        try:
            os.kill(job["pid"], signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        except OSError as exc:
            log.warning("could not signal job %s: %s", job_id, exc)

        def escalate() -> None:
            deadline = time.monotonic() + CANCEL_GRACE_S
            while time.monotonic() < deadline:
                if self.get(job_id)["status"] != "running":
                    return
                time.sleep(0.5)
            _kill_tree(job["pid"])

        threading.Thread(target=escalate, daemon=True).start()
        return self.get(job_id)

    def reconcile(self) -> None:
        """After a restart: reattach to live runners, import finished ones, abandon the rest."""
        with self.db.connect() as conn:
            running = [dict(r) for r in conn.execute("SELECT * FROM jobs WHERE status='running'")]
        for job in running:
            if job["out_dir"] and is_locked(Path(job["out_dir"]) / "runner.lock"):
                self._watch(job["id"])
            else:
                try:
                    self._settle(job["id"], None)
                except Exception as exc:  # one broken job must not stop the Lab from starting
                    log.exception("job %s cannot be settled", job["id"])
                    self._finish(job["id"], "failed", f"cannot settle: {type(exc).__name__}")

    def _watch(self, job_id: int) -> None:
        def wait() -> None:
            proc = self._procs.get(job_id)
            try:
                if proc is not None:
                    self._settle(job_id, proc.wait())
                    self._procs.pop(job_id, None)
                    return
                lock = Path(self.get(job_id)["out_dir"]) / "runner.lock"
                while is_locked(lock):
                    time.sleep(1)
                self._settle(job_id, None)
            except Exception:  # keep the reason on the job instead of losing it with the thread
                log.exception("job %s watcher failed", job_id)
                self._finish(job_id, "failed", "watcher failed; see the Lab log")

        threading.Thread(target=wait, daemon=True, name=f"lab-job-{job_id}").start()

    def _settle(self, job_id: int, code: int | None) -> None:
        job = self.get(job_id)
        out = Path(job["out_dir"]) if job["out_dir"] else None
        done = [p for p in out.glob("bundle-*") if (p / "COMPLETE").is_file()] if out else []
        events = _events(out / "progress.jsonl") if out else []
        last = next((e for e in reversed(events) if e.get("event") == "exit"), {})
        code = last.get("code", code)
        if done:
            try:
                import_bundle(self.db, self.data_dir / "artifacts", done[0])
            except ImportRejected as exc:
                self._finish(job_id, "failed", f"import rejected: {exc.code}: {exc.message}")
                return
            self._finish(job_id, "succeeded", None)
        elif code == 130 or (out and (out / "cancel").exists()):
            self._finish(job_id, "cancelled", None)
        elif code is None:
            self._finish(job_id, "abandoned", "runner is gone and left no complete bundle")
        else:
            self._finish(job_id, "failed",
                         json.dumps({"exit_code": code, "error": last.get("error")}))

    def _finish(self, job_id: int, status: str, error: str | None) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE jobs SET status=?, error=?, finished_at=? WHERE id=? AND status='running'",
                (status, error, time.time(), job_id))
