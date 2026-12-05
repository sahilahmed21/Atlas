"""Flight-recorder storage: one SQLite file, one writer thread that owns the connection.

Source of truth for recorded agent runs. A step is immutable once committed: committing the
same (tenant, run, step, request hash) again returns the stored step, a different hash is a
conflict. Every query is scoped by tenant_id.

# ponytail: single process + single file; move to Postgres only when writer latency or a
# second gateway replica demands it (measure first).
"""

from __future__ import annotations

import asyncio
import queue
import sqlite3
import threading
from dataclasses import astuple, dataclass, fields
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = 2
MAX_BATCH = 128  # most queued operations folded into one transaction

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    tenant_id  TEXT NOT NULL,
    run_id     TEXT NOT NULL,
    created_at REAL NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('open', 'closed', 'incomplete')),
    PRIMARY KEY (tenant_id, run_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS runs_by_created ON runs (tenant_id, created_at);
CREATE TABLE IF NOT EXISTS steps (
    tenant_id         TEXT NOT NULL,
    run_id            TEXT NOT NULL,
    step              INTEGER NOT NULL CHECK (step >= 0),
    req_hash          TEXT NOT NULL,
    req_body          BLOB NOT NULL,
    resp_status       INTEGER NOT NULL,
    resp_body         BLOB NOT NULL,
    is_stream         INTEGER NOT NULL,
    worker_id         TEXT,
    ttft_ms           REAL,
    completion_ms     REAL,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    fault             TEXT,
    outcome           TEXT NOT NULL,
    ts                REAL NOT NULL,
    PRIMARY KEY (tenant_id, run_id, step),
    FOREIGN KEY (tenant_id, run_id) REFERENCES runs (tenant_id, run_id) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS steps_by_run ON steps (tenant_id, run_id, step);
"""


class StepConflict(Exception):
    """Same (tenant, run, step) already recorded with a different request hash."""


class RunClosed(Exception):
    """New step for a run that was explicitly closed."""


class RecorderBusy(Exception):
    """Writer queue is full; the caller should shed load (503)."""


@dataclass(frozen=True)
class Step:
    tenant_id: str
    run_id: str
    step: int
    req_hash: str
    req_body: bytes
    resp_status: int
    resp_body: bytes
    is_stream: bool
    worker_id: str | None
    ttft_ms: float | None
    completion_ms: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    fault: str | None
    outcome: str
    ts: float


_COLS = [f.name for f in fields(Step)]
_SELECT = f"SELECT {', '.join(_COLS)} FROM steps"
_SUMMARY_COLS = [
    c for c in _COLS if c not in {"req_body", "resp_body", "tenant_id", "run_id"}
]


def _row_to_step(row: tuple) -> Step:
    values = list(row)
    values[_COLS.index("is_stream")] = bool(values[_COLS.index("is_stream")])
    return Step(*values)


class Recorder:
    def __init__(self, path: str | Path, max_queue: int = 1000) -> None:
        self.commits = 0  # write transactions committed (batches), for tests and metrics
        self._q: queue.Queue = queue.Queue(maxsize=max_queue)
        self._ready = threading.Event()
        self._closing = threading.Event()
        self._init_error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._writer, args=(str(path),), daemon=True, name="atlas-recorder"
        )
        self._thread.start()
        self._ready.wait()
        if self._init_error is not None:
            raise self._init_error

    # --- writer thread -------------------------------------------------------------------
    def _writer(self, path: str) -> None:
        try:
            conn = sqlite3.connect(path, isolation_level=None)  # explicit transactions below
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"recorder db schema v{version} is newer than this build (v{SCHEMA_VERSION})"
                )
            if version < 1:
                conn.executescript(_SCHEMA)
            elif version < 2:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS steps_by_run "
                    "ON steps (tenant_id, run_id, step)"
                )
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except BaseException as exc:  # surfaced to the constructor
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                try:
                    item = self._q.get(timeout=0.1)
                except queue.Empty:
                    if self._closing.is_set():
                        return
                    continue
                if item is None:
                    return
                batch, stop = [item], False
                while len(batch) < MAX_BATCH:  # group commit: take whatever is already queued
                    try:
                        nxt = self._q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        stop = True
                        break
                    batch.append(nxt)
                self._run_batch(conn, batch)
                if stop:
                    return
        finally:
            conn.close()

    def _run_batch(self, conn: sqlite3.Connection, batch: list) -> None:
        """One transaction for every write in the batch; a SAVEPOINT per write keeps a failing
        write from rolling back its neighbours. Callers are answered only after COMMIT."""
        outcomes, in_tx = [], False
        for fn, fut, loop, write in batch:
            try:
                if write:
                    if not in_tx:
                        conn.execute("BEGIN IMMEDIATE")
                        in_tx = True
                    conn.execute("SAVEPOINT w")
                    try:
                        result = fn(conn)
                        conn.execute("RELEASE w")
                    except BaseException:
                        conn.execute("ROLLBACK TO w")
                        conn.execute("RELEASE w")
                        raise
                else:  # reads need no write transaction
                    result = fn(conn)
            except Exception as exc:
                outcomes.append((fut, loop, None, exc, write))
            else:
                outcomes.append((fut, loop, result, None, write))
        commit_error = None
        if in_tx:
            try:
                conn.execute("COMMIT")
                self.commits += 1
            except Exception as exc:
                commit_error = exc
                conn.execute("ROLLBACK")
        for fut, loop, result, error, write in outcomes:
            if commit_error is not None and write and error is None:
                error = commit_error  # the write did not become durable
            self._resolve(fut, loop, result=result, error=error)

    @staticmethod
    def _resolve(fut, loop, result: Any = None, error: Exception | None = None) -> None:
        if fut is None:
            return

        def deliver() -> None:
            if fut.done():  # caller was cancelled
                return
            if error is not None:
                fut.set_exception(error)
            else:
                fut.set_result(result)

        try:
            loop.call_soon_threadsafe(deliver)
        except RuntimeError:  # loop already closed
            pass

    # --- plumbing -------------------------------------------------------------------------
    async def _submit(
        self, fn: Callable[[sqlite3.Connection], Any], write: bool = False
    ) -> Any:
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        try:
            self._q.put_nowait((fn, fut, loop, write))
        except queue.Full:
            raise RecorderBusy("recorder queue is full") from None
        return await fut

    def close(self) -> None:
        """Stop accepting work, drain what is queued, then stop the writer."""
        if self._closing.is_set():
            return
        self._closing.set()
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass  # the writer exits after draining once it notices _closing
        self._thread.join(timeout=10)

    # --- public API -----------------------------------------------------------------------
    async def get_step(self, tenant_id: str, run_id: str, step: int) -> Step | None:
        def fn(conn):
            row = conn.execute(
                f"{_SELECT} WHERE tenant_id=? AND run_id=? AND step=?",
                (tenant_id, run_id, step),
            ).fetchone()
            return _row_to_step(row) if row else None

        return await self._submit(fn)

    async def commit_step(self, step: Step) -> Step:
        """Idempotent insert. Returns the stored step (the first writer's, on a duplicate)."""

        def fn(conn):
            existing = conn.execute(
                f"{_SELECT} WHERE tenant_id=? AND run_id=? AND step=?",
                (step.tenant_id, step.run_id, step.step),
            ).fetchone()
            if existing:
                stored = _row_to_step(existing)
                if stored.req_hash != step.req_hash:
                    raise StepConflict(
                        f"step {step.step} of run {step.run_id} already recorded "
                        "with a different request"
                    )
                return stored
            run = conn.execute(
                "SELECT status FROM runs WHERE tenant_id=? AND run_id=?",
                (step.tenant_id, step.run_id),
            ).fetchone()
            if run and run[0] == "closed":
                raise RunClosed(f"run {step.run_id} is closed")
            conn.execute(
                "INSERT OR IGNORE INTO runs (tenant_id, run_id, created_at, status) "
                "VALUES (?, ?, ?, 'open')",
                (step.tenant_id, step.run_id, step.ts),
            )
            values = list(astuple(step))
            values[_COLS.index("is_stream")] = int(step.is_stream)
            conn.execute(
                f"INSERT INTO steps ({', '.join(_COLS)}) "
                f"VALUES ({', '.join('?' * len(_COLS))})",
                values,
            )
            return step

        return await self._submit(fn, write=True)

    def mark_incomplete(self, tenant_id: str, run_id: str) -> bool:
        """Best-effort flag for a run whose step was lost.

        Never blocks the request path and never raises when the queue is full; the caller is
        already on a cancelled/disconnected stream and should not be delayed by a full recorder.
        """

        def fn(conn):
            conn.execute(
                "INSERT OR IGNORE INTO runs (tenant_id, run_id, created_at, status) "
                "VALUES (?, ?, strftime('%s','now'), 'incomplete')",
                (tenant_id, run_id),
            )
            conn.execute(
                "UPDATE runs SET status='incomplete' WHERE tenant_id=? AND run_id=?",
                (tenant_id, run_id),
            )

        try:
            self._q.put_nowait((fn, None, None, True))
        except queue.Full:
            return False
        return True

    async def close_run(self, tenant_id: str, run_id: str) -> str | None:
        """open -> closed. incomplete/closed stay as they are. None if the run is unknown."""

        def fn(conn):
            row = conn.execute(
                "SELECT status FROM runs WHERE tenant_id=? AND run_id=?", (tenant_id, run_id)
            ).fetchone()
            if row is None:
                return None
            if row[0] == "open":
                conn.execute(
                    "UPDATE runs SET status='closed' WHERE tenant_id=? AND run_id=?",
                    (tenant_id, run_id),
                )
                return "closed"
            return row[0]

        return await self._submit(fn, write=True)

    async def purge_before(self, cutoff_ts: float) -> int:
        """Retention: delete runs (and their steps, via cascade) created before cutoff_ts."""

        def fn(conn):
            return conn.execute("DELETE FROM runs WHERE created_at < ?", (cutoff_ts,)).rowcount

        return await self._submit(fn, write=True)

    async def get_run(
        self,
        tenant_id: str,
        run_id: str,
        *,
        limit: int = 50,
        after_step: int = -1,
    ) -> dict[str, Any] | None:
        """Return a run and a page of step summaries ordered by step.

        `limit=0` returns no steps; `has_more`/`next_step` let a caller page without guessing.
        """
        limit = max(0, min(int(limit), 500))
        after_step = max(-1, int(after_step))

        def fn(conn):
            run = conn.execute(
                "SELECT status, created_at FROM runs WHERE tenant_id=? AND run_id=?",
                (tenant_id, run_id),
            ).fetchone()
            if run is None:
                return None
            fetch_limit = limit + 1 if limit > 0 else 1
            rows = conn.execute(
                f"SELECT {', '.join(_SUMMARY_COLS)} FROM steps "
                "WHERE tenant_id=? AND run_id=? AND step > ? "
                "ORDER BY step LIMIT ?",
                (tenant_id, run_id, after_step, fetch_limit),
            ).fetchall()
            has_more = len(rows) > limit if limit > 0 else bool(rows)
            rows = rows[:limit]
            steps = [
                {**dict(zip(_SUMMARY_COLS, r)), "is_stream": bool(r[_SUMMARY_COLS.index("is_stream")])}
                for r in rows
            ]
            return {
                "run_id": run_id,
                "status": run[0],
                "created_at": run[1],
                "steps": steps,
                "has_more": has_more,
                "next_step": steps[-1]["step"] if steps else after_step,
            }

        return await self._submit(fn)
