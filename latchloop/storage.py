"""One short transaction per repository operation. The board is a separate database."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator


RUN_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, scenario TEXT NOT NULL, phase TEXT NOT NULL,
    revision INTEGER NOT NULL, proposal TEXT NOT NULL, digest TEXT NOT NULL,
    created REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL REFERENCES runs(id), seq INTEGER NOT NULL,
    event TEXT NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL,
    meta TEXT NOT NULL, at REAL NOT NULL,
    prev TEXT NOT NULL, checksum TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS commands (
    command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs(id), result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    run_id TEXT PRIMARY KEY REFERENCES runs(id),
    effect_key TEXT NOT NULL UNIQUE, body TEXT NOT NULL, digest TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, not_before REAL NOT NULL DEFAULT 0,
    lease_token TEXT, lease_until REAL NOT NULL DEFAULT 0, receipt TEXT
);
CREATE INDEX IF NOT EXISTS runs_updated ON runs(updated DESC);
"""

BOARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS publications (
    receipt TEXT PRIMARY KEY, run_id TEXT NOT NULL, effect_key TEXT NOT NULL,
    body TEXT NOT NULL, digest TEXT NOT NULL, posted REAL NOT NULL, dedup_slot TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS by_run ON publications(run_id);
"""


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA synchronous = FULL")
    return db


def initialize(path: Path, ddl: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = connect(path)
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(ddl)
    finally:
        db.close()


@contextmanager
def transaction(path: Path, *, write: bool = True) -> Iterator[sqlite3.Connection]:
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
