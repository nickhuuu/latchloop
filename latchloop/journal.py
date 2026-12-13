"""An append-only application journal with local replay and consistency checks."""

from __future__ import annotations

import json

from .workflow import Conflict, canonical, effect_key, fingerprint, machine, transition

ZERO = "0" * 64


def append(db, run_id: str, event: str, meta: dict, at: float) -> str:
    row = db.execute("SELECT phase FROM runs WHERE id=?", (run_id,)).fetchone()
    before = row["phase"]
    after = transition(machine(before), event)
    tail = db.execute(
        "SELECT seq, checksum FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1", (run_id,)
    ).fetchone()
    seq, prev = (tail["seq"] + 1, tail["checksum"]) if tail else (1, ZERO)
    record = {"run_id": run_id, "seq": seq, "event": event, "before": before,
              "after": after, "meta": meta, "at": float(at), "prev": prev}
    db.execute(
        "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, seq, event, before, after, canonical(meta), at, prev, fingerprint(record)),
    )
    db.execute("UPDATE runs SET phase=?, updated=? WHERE id=?", (after, at, run_id))
    return after


def history(db, run_id: str) -> list[dict]:
    return [dict(row) | {"meta": json.loads(row["meta"])} for row in db.execute(
        "SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,)
    )]


def replay(snapshot: dict) -> dict:
    """Independently fold observed transitions and check the materialized projection."""
    def require(ok, message):
        if not ok:
            raise Conflict(f"Journal mismatch: {message}")

    model, prev = machine(), ZERO
    revision, attempts, key, receipt, digest = 0, 0, None, None, None
    for seq, row in enumerate(snapshot["events"], 1):
        item = dict(row)
        checksum = item.pop("checksum")
        require(item["seq"] == seq and item["run_id"] == snapshot["id"], "sequence")
        require(item["prev"] == prev and fingerprint(item) == checksum, "checksum")
        require(item["before"] == model.state, "source state")
        event, meta = item["event"], item["meta"]
        require(transition(model, event) == item["after"], "target state")
        if event in ("draft", "revise"):
            revision += 1
            # A replay uses the original proposal, never today’s planner or fixtures.
            digest = fingerprint(meta["proposal"])
            require(meta["revision"] == revision and meta["digest"] == digest, "draft")
        if event in ("approve", "reject"):
            require(meta["revision"] == revision and meta["digest"] == digest, "decision")
        if event == "approve":
            key = effect_key(snapshot["id"], revision, digest)
            require(meta["effect_key"] == key, "approval binding")
        if event in ("claim", "reclaim"):
            attempts += 1
            require(meta["attempt"] == attempts and meta["effect_key"] == key, "attempt")
        if event == "ack":
            receipt = meta["receipt"]
        prev = checksum
    require(model.state == snapshot["phase"] and revision == snapshot["revision"], "checkpoint")
    require(digest == snapshot["digest"] == fingerprint(snapshot["proposal"]), "content")
    delivery = snapshot["outbox"]
    require((delivery is None) == (key is None), "outbox presence")
    if delivery:
        require(delivery["effect_key"] == key and delivery["digest"] == digest, "outbox identity")
        require(delivery["attempts"] == attempts and delivery["receipt"] == receipt, "receipt")
    return {"phase": model.state, "events": len(snapshot["events"]), "head": prev, "attempts": attempts}
