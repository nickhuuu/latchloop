"""A local stand-in for an independently committing, idempotent publishing API."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import time
from uuid import uuid4

from .storage import BOARD_SCHEMA, initialize, transaction
from .workflow import Conflict, canonical, fingerprint


@dataclass(frozen=True)
class Delivery:
    receipt: str
    reused: bool
    run_id: str
    key: str
    digest: str


class LocalBoard:
    def __init__(self, path: Path, clock=time.time):
        self.path = path
        self.clock = clock
        initialize(path, BOARD_SCHEMA)

    def _dedup_slot(self, key: str) -> str:
        return key

    def publish(self, run_id: str, key: str, body: dict) -> Delivery:
        digest = fingerprint(body)
        slot = self._dedup_slot(key)
        with transaction(self.path) as db:
            existing = db.execute(
                "SELECT * FROM publications WHERE dedup_slot = ?", (slot,)
            ).fetchone()
            if existing:
                if existing["digest"] != digest or existing["run_id"] != run_id:
                    raise Conflict("Operation key reused with different content.")
                return Delivery(existing["receipt"], True, run_id, key, digest)
            receipt = uuid4().hex
            db.execute(
                "INSERT INTO publications VALUES (?, ?, ?, ?, ?, ?, ?)",
                (receipt, run_id, key, canonical(body), digest, self.clock(), slot),
            )
            return Delivery(receipt, False, run_id, key, digest)

    def read(self, run_id: str) -> list[dict]:
        with transaction(self.path, write=False) as db:
            rows = db.execute(
                "SELECT * FROM publications WHERE run_id = ? ORDER BY posted, rowid", (run_id,)
            ).fetchall()
        return [dict(row) | {"body": json.loads(row["body"])} for row in rows]
