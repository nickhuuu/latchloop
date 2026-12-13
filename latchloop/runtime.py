"""A durable outbox worker that can stop anywhere between two database commits."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import time
from uuid import uuid4

from .board import Delivery, LocalBoard
from .journal import append, history, replay
from .storage import RUN_SCHEMA, initialize, transaction
from .workflow import Busy, Conflict, Fenced, Invalid, NotFound, canonical, draft, effect_key, fingerprint


@dataclass(frozen=True)
class Lease:
    run_id: str
    token: str
    key: str
    body: dict
    attempt: int


class Runtime:
    def __init__(self, directory, *, clock=time.time, lease_seconds=4.0, board=None):
        if not 0 < lease_seconds <= 3600:
            raise Invalid("lease_seconds must be in (0, 3600].")
        self.path = Path(directory) / "runs.sqlite3"
        self.clock, self.lease_seconds = clock, lease_seconds
        initialize(self.path, RUN_SCHEMA)
        self.board = board if board is not None else LocalBoard(Path(directory) / "board.sqlite3", clock)

    @staticmethod
    def _run(db, run_id):
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise NotFound(run_id)
        return row

    def _once(self, command_id, request, handler):
        if not isinstance(command_id, str) or not re.fullmatch(r"[A-Za-z0-9:_-]{1,100}", command_id):
            raise Invalid("A command_id of 1–100 letters, digits, colons, hyphens or underscores is required.")
        sig = fingerprint(request)
        with transaction(self.path) as db:
            existing = db.execute(
                "SELECT * FROM commands WHERE command_id=?", (command_id,)
            ).fetchone()
            if existing:
                if existing["fingerprint"] != sig:
                    raise Conflict("This command_id belongs to a different request.")
                return json.loads(existing["result"])
            run_id = handler(db, self.clock())
            row = self._run(db, run_id)
            result = {field: row[field] for field in ("id", "phase", "revision", "digest")}
            db.execute("INSERT INTO commands VALUES (?, ?, ?, ?)",
                       (command_id, sig, run_id, canonical(result)))
            return result

    def start(self, scenario: str, command_id: str) -> dict:
        def create(db, now):
            proposal = draft(scenario, 1)
            run_id = uuid4().hex
            digest = fingerprint(proposal)
            db.execute("INSERT INTO runs VALUES (?, ?, 'new', 1, ?, ?, ?, ?)",
                       (run_id, scenario, canonical(proposal), digest, now, now))
            append(db, run_id, "draft", {"revision": 1, "digest": digest, "proposal": proposal}, now)
            return run_id

        return self._once(command_id, ["start", scenario], create)

    def decide(self, run_id: str, action: str, revision: int, digest: str, command_id: str) -> dict:
        if action not in ("approve", "reject", "revise"):
            raise Invalid("Expected approve, reject or revise.")
        if type(revision) is not int or revision < 1 or not isinstance(digest, str):
            raise Invalid("An integer revision and a string digest are required.")

        def apply(db, now):
            run = self._run(db, run_id)
            if (run["revision"], run["digest"]) != (revision, digest):
                raise Conflict("The proposal changed. Review the current revision.")
            if fingerprint(json.loads(run["proposal"])) != digest:
                raise Conflict("The checkpoint does not match its proposal.")
            meta = {"revision": revision, "digest": digest}
            if action == "revise":
                body = draft(run["scenario"], revision + 1)
                meta = {"revision": revision + 1, "digest": fingerprint(body), "proposal": body}
                db.execute("UPDATE runs SET revision=?, proposal=?, digest=? WHERE id=?",
                           (revision + 1, canonical(body), meta["digest"], run_id))
            if action == "approve":
                meta["effect_key"] = effect_key(run_id, revision, digest)
            append(db, run_id, action, meta, now)
            if action == "approve":
                # No crash can leave an approval without its exact outgoing tool call.
                db.execute("INSERT INTO outbox (run_id,effect_key,body,digest) VALUES (?,?,?,?)",
                           (run_id, meta["effect_key"], run["proposal"], digest))
            return run_id

        return self._once(command_id, [run_id, action, revision, digest], apply)

    def claim(self, run_id: str) -> Lease:
        with transaction(self.path) as db:
            run, now = self._run(db, run_id), self.clock()
            if run["phase"] not in ("ready", "delivering"):
                raise Conflict("Only an approved, unfinished run can be delivered.")
            row = db.execute("SELECT * FROM outbox WHERE run_id=?", (run_id,)).fetchone()
            if not row or row["receipt"]:
                raise Conflict("Pending outbox entry expected.")
            if max(row["not_before"], row["lease_until"]) > now:
                raise Busy("Another worker holds the lease or the retry timer is active.")
            body = json.loads(row["body"])
            key = effect_key(run_id, run["revision"], run["digest"])
            if (row["digest"] != run["digest"] or fingerprint(body) != run["digest"]
                    or row["body"] != run["proposal"] or key != row["effect_key"]):
                raise Conflict("The outbox no longer matches the approved proposal.")
            token, attempt, until = uuid4().hex, row["attempts"] + 1, now + self.lease_seconds
            db.execute(
                "UPDATE outbox SET lease_token=?, lease_until=?, attempts=?, not_before=0 WHERE run_id=?",
                (token, until, attempt, run_id),
            )
            event = "reclaim" if run["phase"] == "delivering" else "claim"
            append(db, run_id, event, {"attempt": attempt, "effect_key": key, "lease_until": until}, now)
            return Lease(run_id, token, key, body, attempt)

    def finish(self, lease: Lease, delivery: Delivery | None) -> None:
        """None means a known pre-send transient failure, not a negative remote acknowledgement."""
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM outbox WHERE run_id=?", (lease.run_id,)).fetchone()
            now = self.clock()
            if (not row or row["lease_token"] != lease.token or row["lease_until"] <= now
                    or row["effect_key"] != lease.key):
                raise Fenced("This lease expired or another worker took over.")
            if delivery is None:
                next_time = now + min(60, 2 ** min(lease.attempt - 1, 6))
                receipt = None
                event, meta = "defer", {"retry_at": next_time, "reason": "synthetic pre-send failure"}
            else:
                if not delivery.receipt or (delivery.run_id, delivery.key, delivery.digest) != (
                    lease.run_id, row["effect_key"], row["digest"]
                ):
                    raise Conflict("Receipt does not belong to the leased effect.")
                next_time, receipt = 0, delivery.receipt
                event, meta = "ack", {"receipt": receipt, "reused": delivery.reused}
            db.execute(
                "UPDATE outbox SET receipt=?, lease_token=NULL, lease_until=0, not_before=? WHERE run_id=?",
                (receipt, next_time, lease.run_id),
            )
            append(db, lease.run_id, event, meta, now)

    def step(self, run_id: str, fault: str = "none", *, after_delivery=None) -> dict:
        if fault not in ("none", "interrupt", "transient"):
            raise Invalid("Unknown fault.")
        lease = self.claim(run_id)
        if fault == "transient":
            self.finish(lease, None)
            return {"outcome": "deferred"}
        # There is intentionally NO transaction on the runs database around this call.
        delivered = self.board.publish(run_id, lease.key, lease.body)
        if after_delivery is not None:
            after_delivery()  # Process-death seam used only by the integration test.
        if fault == "interrupt":
            return {"outcome": "interrupted"}  # Lost acknowledgement; the lease must expire.
        self.finish(lease, delivered)
        return {"outcome": "acknowledged", "reused": delivered.reused, "receipt": delivered.receipt}

    def drain(self, limit: int = 25) -> dict:
        """One bounded background pass. Candidate discovery never grants a lease."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise Invalid("Choose a batch size between 1 and 100.")
        now = self.clock()
        with transaction(self.path, write=False) as db:
            due = [row["id"] for row in db.execute(
                "SELECT r.id FROM runs r JOIN outbox o ON o.run_id=r.id "
                "WHERE r.phase IN ('ready','delivering') AND o.receipt IS NULL "
                "AND o.not_before<=? AND o.lease_until<=? ORDER BY r.updated, r.id LIMIT ?",
                (now, now, limit),
            )]
        completed, skipped = [], []
        for run_id in due:
            try:
                result = self.step(run_id)
                completed.append({"id": run_id, "reused": result["reused"]})
            except (Busy, Fenced):
                skipped.append(run_id)
            except Conflict:
                # Another worker may have completed the run after the read above.
                # Do not silence a genuine consistency failure.
                if self.snapshot(run_id)["phase"] != "done":
                    raise
                skipped.append(run_id)
        return {"examined": len(due), "completed": completed, "skipped": skipped}

    def snapshot(self, run_id: str) -> dict:
        with transaction(self.path, write=False) as db:
            result = dict(self._run(db, run_id))
            result["proposal"] = json.loads(result["proposal"])
            row = db.execute(
                "SELECT effect_key, digest, attempts, not_before, lease_until, receipt "
                "FROM outbox WHERE run_id=?", (run_id,)
            ).fetchone()
            result["outbox"] = dict(row) if row else None
            result["events"] = history(db, run_id)
        result["journal"] = replay(result)
        # The board is independently committed. This is an observation, not a cross-DB snapshot.
        result["publications"] = self.board.read(run_id)
        if result["phase"] == "done":
            record = result["outbox"]
            if not any(
                p["receipt"] == record["receipt"] and p["effect_key"] == record["effect_key"]
                and p["digest"] == record["digest"] == fingerprint(p["body"])
                for p in result["publications"]
            ):
                raise Conflict("The recorded receipt is missing from this board.")
        result["now"] = self.clock()
        return result

    def recent(self) -> list[dict]:
        with transaction(self.path, write=False) as db:
            return [dict(row) for row in db.execute(
                "SELECT id, scenario, phase, revision, updated FROM runs ORDER BY updated DESC, rowid DESC LIMIT 25"
            )]
