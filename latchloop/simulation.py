"""Paired fault injection: same schedule and runtime; only the sink's dedup policy changes."""

from __future__ import annotations

import math
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from .board import LocalBoard
from .runtime import Runtime
from .workflow import Invalid, SCENARIOS


class DemoClock:
    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class AppendOnlyBaseline(LocalBoard):
    """An intentionally non-deduplicating board. Only the temporary comparison uses it."""

    def _dedup_slot(self, key: str) -> str:
        return uuid4().hex


def compare(runs: int = 20, every: int = 4) -> dict:
    if not 1 <= runs <= 1000 or not 1 <= every <= runs:
        raise Invalid("Use 1 <= every <= runs <= 1000.")
    results = {}
    with TemporaryDirectory(prefix="latchloop-compare-") as scratch:
        for label, board_cls in (("append_only", AppendOnlyBaseline), ("idempotent", LocalBoard)):
            root = Path(scratch) / label
            clock = DemoClock()
            runtime = Runtime(root, clock=clock, board=board_cls(root / "board.sqlite3", clock))
            attempts = posts = reused = done = 0
            elapsed_ms = []
            for index in range(1, runs + 1):
                started = perf_counter()
                proposal = runtime.start(list(SCENARIOS)[index % len(SCENARIOS)], f"new-{index}")
                rid = proposal["id"]
                runtime.decide(rid, "approve", proposal["revision"], proposal["digest"], f"yes-{index}")
                if index % every == 0:
                    runtime.step(rid, "interrupt")
                    clock.advance(runtime.lease_seconds + 1)
                    runtime = Runtime(root, clock=clock, board=board_cls(root / "board.sqlite3", clock))
                report = runtime.step(rid)
                observed = runtime.snapshot(rid)
                done += observed["phase"] == "done"
                attempts += observed["outbox"]["attempts"]
                posts += len(observed["publications"])
                reused += report["reused"]
                elapsed_ms.append((perf_counter() - started) * 1000)
            results[label] = {"done": done, "attempts": attempts, "publications": posts,
                              "duplicates": posts - done, "receipts_reused": reused,
                              "observed_median_ms": round(median(elapsed_ms), 3),
                              "observed_p95_ms": round(sorted(elapsed_ms)[math.ceil(.95 * runs) - 1], 3)}
    return {"runs_per_arm": runs, "interrupt_every": every, "interruptions_per_arm": runs // every,
            "clock": "virtual lease time; wall-clock timings exclude real waiting", "arms": results}
