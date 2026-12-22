"""lab.db: SQLite in WAL mode, written only by the Lab."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE experiments (
    id         INTEGER PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('routing', 'eval')),
    status     TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'frozen', 'archived')),
    spec_json  TEXT NOT NULL,
    spec_hash  TEXT UNIQUE,
    created_at REAL NOT NULL,
    frozen_at  REAL,
    CHECK (status = 'draft' OR spec_hash IS NOT NULL)
);
CREATE TRIGGER experiments_spec_immutable
BEFORE UPDATE OF spec_json, spec_hash, kind, id ON experiments WHEN OLD.status != 'draft'
BEGIN SELECT RAISE(ABORT, 'experiment is frozen'); END;
CREATE TRIGGER experiments_no_unfreeze
BEFORE UPDATE OF status ON experiments WHEN OLD.status != 'draft' AND NEW.status = 'draft'
BEGIN SELECT RAISE(ABORT, 'experiment is frozen'); END;
CREATE TRIGGER experiments_no_delete
BEFORE DELETE ON experiments WHEN OLD.status != 'draft'
BEGIN SELECT RAISE(ABORT, 'experiment is frozen'); END;

CREATE TABLE jobs (
    id              INTEGER PRIMARY KEY,
    experiment_id   INTEGER NOT NULL REFERENCES experiments(id),
    resource        TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN
                    ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'abandoned')),
    idempotency_key TEXT NOT NULL UNIQUE,
    pid             INTEGER,
    out_dir         TEXT,
    created_at      REAL NOT NULL,
    finished_at     REAL,
    error           TEXT
);
CREATE UNIQUE INDEX jobs_one_running_per_resource ON jobs(resource) WHERE status = 'running';

CREATE TABLE bundles (
    hash          TEXT PRIMARY KEY,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id),
    spec_hash     TEXT NOT NULL,
    class         TEXT NOT NULL CHECK (class IN ('primary', 'exploratory')),
    manifest_json TEXT NOT NULL,
    imported_at   REAL NOT NULL
);
CREATE INDEX bundles_by_experiment ON bundles(experiment_id);
CREATE TRIGGER bundles_spec_match
BEFORE INSERT ON bundles WHEN NEW.spec_hash IS NOT
    (SELECT spec_hash FROM experiments WHERE id = NEW.experiment_id AND status != 'draft')
BEGIN SELECT RAISE(ABORT, 'spec_hash does not match a frozen experiment'); END;

CREATE TABLE cells (
    bundle_hash   TEXT NOT NULL REFERENCES bundles(hash),
    experiment_id INTEGER NOT NULL REFERENCES experiments(id),
    block         INTEGER NOT NULL,
    cell          TEXT NOT NULL,
    data_json     TEXT NOT NULL,
    PRIMARY KEY (bundle_hash, block, cell),
    UNIQUE (experiment_id, block, cell)
);
CREATE TABLE requests (
    bundle_hash TEXT NOT NULL,
    block       INTEGER NOT NULL,
    cell        TEXT NOT NULL,
    idx         INTEGER NOT NULL,
    data_json   TEXT NOT NULL,
    PRIMARY KEY (bundle_hash, block, cell, idx),
    FOREIGN KEY (bundle_hash, block, cell) REFERENCES cells(bundle_hash, block, cell)
);
CREATE TABLE engine_snapshots (
    bundle_hash TEXT NOT NULL REFERENCES bundles(hash),
    seq         INTEGER NOT NULL,
    data_json   TEXT NOT NULL,
    PRIMARY KEY (bundle_hash, seq)
);
CREATE TABLE eval_trials (
    bundle_hash       TEXT NOT NULL REFERENCES bundles(hash),
    arm               TEXT NOT NULL,
    task              TEXT NOT NULL,
    trial             INTEGER NOT NULL,
    attempt           INTEGER NOT NULL,
    seed              INTEGER,
    run_id            TEXT,
    status            TEXT NOT NULL,
    scored            INTEGER NOT NULL,
    passed_strict     INTEGER,
    passed_normalized INTEGER,
    grader_version    TEXT,
    tags              TEXT,
    final_text        TEXT,
    PRIMARY KEY (bundle_hash, arm, task, trial)
);
CREATE TABLE analyses (
    experiment_id    INTEGER PRIMARY KEY REFERENCES experiments(id),
    inputs_hash      TEXT NOT NULL,
    analysis_version TEXT NOT NULL,
    result_json      TEXT NOT NULL,
    created_at       REAL NOT NULL
);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                conn.executescript(
                    f"BEGIN IMMEDIATE;{SCHEMA}PRAGMA user_version={SCHEMA_VERSION};COMMIT;"
                )
            elif version != SCHEMA_VERSION:
                raise RuntimeError(f"{path} has schema v{version}; need v{SCHEMA_VERSION}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            # So that INSERT OR REPLACE cannot sidestep the delete trigger.
            conn.execute("PRAGMA recursive_triggers=ON")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
