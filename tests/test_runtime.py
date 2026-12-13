"""Correctness and crash-window tests. No network or model key required."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from latchloop.journal import replay
from latchloop.runtime import Runtime
from latchloop.simulation import DemoClock, compare
from latchloop.storage import transaction
from latchloop.workflow import Busy, Conflict, Fenced, Invalid, SCENARIOS, machine, transition


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.clock = DemoClock()
        self.rt = Runtime(self.root, clock=self.clock)
        self.run = self.rt.start("atlas", "start:1")
        self.rid = self.run["id"]

    def decide(self, action="approve", run=None, key="yes:1"):
        run = self.run if run is None else run
        return self.rt.decide(run["id"], action, run["revision"], run["digest"], key)

    def snap(self):
        return self.rt.snapshot(self.rid)

    def test_transitions_is_the_gate_no_generated_shortcuts(self):
        fsm = machine()
        self.assertFalse(hasattr(fsm, "to_done"))
        with self.assertRaises(Conflict):
            transition(fsm, "ack")
        self.assertEqual(transition(fsm, "draft"), "review")
        with self.assertRaises(Conflict):
            transition(fsm, "claim")

    def test_planner_excludes_internal_details(self):
        s = self.snap()
        self.assertEqual(len(s["proposal"]["items"]), 2)
        self.assertNotIn("Internal build rotation", str(s))
        self.assertEqual(s["phase"], "review")
        with self.assertRaises(Conflict):
            self.rt.step(self.rid)
        self.assertIsNone(self.snap()["outbox"])

    def test_same_command_returns_original_result_and_rejects_rebinding(self):
        self.assertEqual(self.run, self.rt.start("atlas", "start:1"))
        accepted = self.decide()
        self.rt.step(self.rid)
        self.assertEqual(self.decide(), accepted)
        self.assertEqual(self.snap()["phase"], "done")
        self.assertEqual(len(self.snap()["events"]), 4)
        with self.assertRaises(Conflict):
            self.rt.start("brook", "start:1")
        with self.assertRaises(Conflict):
            self.decide("reject")

    def test_old_review_cannot_approve_even_after_digest_cycles_back(self):
        second = self.decide("revise", key="edit:1")
        third = self.decide("revise", run=second, key="edit:2")
        self.assertNotEqual(second["digest"], third["digest"])
        self.assertEqual(self.run["digest"], third["digest"])
        with self.assertRaises(Conflict):
            self.decide()
        self.assertIsNone(self.snap()["outbox"])
        self.decide(run=third)
        self.assertEqual(self.snap()["revision"], 3)

    def test_rejection_is_terminal(self):
        self.decide("reject")
        for op in ("revise", "approve"):
            with self.assertRaises(Conflict):
                self.decide(op, key=op)
        with self.assertRaises(Conflict):
            self.rt.step(self.rid)
        self.assertEqual(self.snap()["phase"], "rejected")
        self.assertEqual(self.snap()["publications"], [])

    def test_approval_and_outbox_rollback_together(self):
        with transaction(self.rt.path) as db:
            db.execute("""CREATE TRIGGER deny_publish BEFORE INSERT ON outbox
                       BEGIN SELECT RAISE(ABORT, 'test abort'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.decide()
        self.assertEqual(self.snap()["phase"], "review")
        self.assertIsNone(self.snap()["outbox"])
        self.assertEqual(len(self.snap()["events"]), 1)
        with transaction(self.rt.path) as db:
            db.execute("DROP TRIGGER deny_publish")
        self.assertEqual(self.decide()["phase"], "ready")

    def test_process_exit_after_commit_recovers_same_receipt(self):
        self.decide()
        # Process really terminates after the independent board commit. No finally/
        # exception cleanup can turn it into a successful run acknowledgement.
        program = """
import os, sys
from latchloop.runtime import Runtime
from latchloop.simulation import DemoClock
Runtime(sys.argv[1], clock=DemoClock()).step(sys.argv[2], after_delivery=lambda: os._exit(79))
"""
        child = subprocess.run([sys.executable, "-B", "-c", program, str(self.root), self.rid],
                               cwd=Path(__file__).resolve().parents[1], timeout=20)
        self.assertEqual(child.returncode, 79)
        first = self.snap()
        self.assertEqual(first["phase"], "delivering")
        self.assertEqual(len(first["publications"]), 1)
        self.assertIsNone(first["outbox"]["receipt"])
        self.rt = Runtime(self.root, clock=self.clock)
        with self.assertRaises(Busy):
            self.rt.step(self.rid)
        self.clock.advance(self.rt.lease_seconds)
        self.assertTrue(self.rt.step(self.rid)["reused"])
        final = self.snap()
        self.assertEqual(final["outbox"]["receipt"], first["publications"][0]["receipt"])
        self.assertEqual(final["outbox"]["effect_key"], first["outbox"]["effect_key"])
        self.assertEqual(final["publications"], first["publications"])
        self.assertEqual(final["journal"]["attempts"], 2)
        self.assertEqual(final["phase"], "done")

    def test_crash_before_send_and_late_worker_are_fenced(self):
        self.decide()
        stale = self.rt.claim(self.rid)
        self.clock.advance(5)
        new = self.rt.claim(self.rid)
        self.assertEqual(new.key, stale.key)
        self.assertNotEqual(new.token, stale.token)
        first = self.rt.board.publish(stale.run_id, stale.key, stale.body)
        second = self.rt.board.publish(new.run_id, new.key, new.body)
        with self.assertRaises(Fenced):
            self.rt.finish(stale, first)
        self.assertEqual(self.snap()["phase"], "delivering")
        self.rt.finish(new, second)
        self.assertTrue(second.reused)
        self.assertEqual(len(self.snap()["publications"]), 1)

    def test_cross_run_receipt_and_digest_swap_rejected(self):
        other = self.rt.start("brook", "start:2")
        self.decide()
        self.decide(run=other, key="yes:2")
        a, b = self.rt.claim(self.rid), self.rt.claim(other["id"])
        da = self.rt.board.publish(a.run_id, a.key, a.body)
        db = self.rt.board.publish(b.run_id, b.key, b.body)
        for bad in (db, replace(da, digest=db.digest), replace(da, key=b.key)):
            with self.assertRaises(Conflict):
                self.rt.finish(a, bad)
        self.assertIsNone(self.snap()["outbox"]["receipt"])
        self.rt.finish(a, da)
        self.assertEqual(self.snap()["phase"], "done")

    def test_replay_uses_frozen_original_proposal(self):
        self.decide()
        self.rt.step(self.rid)
        original = self.snap()
        with patch.dict(SCENARIOS, {}, clear=True):
            self.assertEqual(self.snap(), original)

    def test_modified_journal_and_projection_are_detected(self):
        self.decide()
        s = self.snap()
        changed = deepcopy(s)
        changed["events"][0]["meta"]["proposal"]["items"].append("changed")
        with self.assertRaisesRegex(Conflict, "checksum"):
            replay(changed)
        s["outbox"]["attempts"] = 7
        with self.assertRaisesRegex(Conflict, "receipt"):
            replay(s)

    def test_tool_rejects_reusing_key_for_other_content(self):
        self.decide()
        lease = self.rt.claim(self.rid)
        board = self.rt.board
        board.publish(self.rid, lease.key, lease.body)
        with self.assertRaises(Conflict):
            board.publish(self.rid, lease.key, {"items": []})
        self.assertEqual(len(board.read(self.rid)), 1)

    def test_modified_outbox_cannot_be_sent(self):
        self.decide()
        with transaction(self.rt.path) as db:
            db.execute("UPDATE outbox SET body='{}'")
        with self.assertRaises(Conflict):
            self.rt.step(self.rid)
        self.assertEqual(self.rt.board.read(self.rid), [])

    def test_retry_timer_has_bounded_backoff(self):
        self.decide()
        for seconds in (1, 2, 4, 8, 16, 32, 60, 60):
            self.rt.step(self.rid, "transient")
            self.assertEqual(self.snap()["outbox"]["not_before"] - self.clock(), seconds)
            with self.assertRaises(Busy):
                self.rt.claim(self.rid)
            self.clock.advance(seconds)
        self.assertEqual(self.snap()["publications"], [])
        self.rt.step(self.rid)
        self.assertEqual(len(self.snap()["publications"]), 1)

    def test_eight_concurrent_decisions_and_claims(self):
        def race(fn):
            line = threading.Barrier(8, timeout=10)
            def runner(_):
                line.wait()
                try:
                    return fn()
                except Busy:
                    return None
            with ThreadPoolExecutor(max_workers=8) as pool:
                return list(pool.map(runner, range(8)))
        results = race(self.decide)
        self.assertTrue(all(item == results[0] for item in results))
        claims = race(lambda: self.rt.claim(self.rid))
        self.assertEqual(sum(c is not None for c in claims), 1)
        self.assertEqual([e["event"] for e in self.snap()["events"]], ["draft", "approve", "claim"])

    def test_comparison_measures_effects_not_just_completed_runs(self):
        scores = compare(8, 2)["arms"]
        for arm in scores.values():
            self.assertEqual((arm["done"], arm["attempts"]), (8, 12))
        self.assertEqual(scores["append_only"]["duplicates"], 4)
        self.assertEqual(scores["idempotent"]["duplicates"], 0)
        self.assertEqual(scores["idempotent"]["receipts_reused"], 4)

    def test_drain_skips_unapproved_and_future_work_then_resumes(self):
        self.assertEqual(self.rt.drain()["examined"], 0)
        self.decide()
        second = self.rt.start("brook", "start:other")
        self.decide(run=second, key="yes:other")
        self.rt.step(self.rid, "interrupt")
        self.rt.step(second["id"], "transient")
        self.assertEqual(self.rt.drain()["examined"], 0)
        self.clock.advance(1)
        restored = Runtime(self.root, clock=self.clock)
        self.assertEqual(restored.drain()["completed"], [{"id": second["id"], "reused": False}])
        self.clock.advance(3)
        self.assertEqual(restored.drain()["completed"], [{"id": self.rid, "reused": True}])
        self.assertEqual(restored.drain()["examined"], 0)
        for rid in (self.rid, second["id"]):
            self.assertEqual(len(restored.snapshot(rid)["publications"]), 1)

    def test_drain_limit_is_real(self):
        self.decide()
        other = self.rt.start("orbit", "start:more")
        self.decide(run=other, key="yes:more")
        self.assertEqual(len(self.rt.drain(1)["completed"]), 1)
        self.assertEqual(len(self.rt.drain(1)["completed"]), 1)
        with self.assertRaises(Invalid):
            self.rt.drain(0)

    def test_invalid_inputs_do_not_create_more_runs(self):
        for draft, key in (("bogus", "ok"), ("atlas", ""), ("atlas", 2)):
            with self.assertRaises(Invalid):
                self.rt.start(draft, key)
        with self.assertRaises(Invalid):
            self.rt.decide(self.rid, "approve", True, self.run["digest"], "bad-type")
        with self.assertRaises(Invalid):
            compare(1, 0)
        self.assertEqual(len(self.rt.recent()), 1)
