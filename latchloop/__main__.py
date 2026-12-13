"""Run the local workbench, deterministic walk-through or paired comparison."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from .runtime import Runtime
from .server import LabServer
from .simulation import DemoClock, compare
from .workflow import Conflict, Invalid, NotFound


def walkthrough() -> dict:
    with TemporaryDirectory(prefix="latchloop-demo-") as root:
        clock = DemoClock()
        worker = Runtime(root, clock=clock)
        record = worker.start("atlas", "draft:1")
        rid = record["id"]
        worker.decide(rid, "approve", 1, record["digest"], "approve:1")
        worker.step(rid, "interrupt")
        pending = worker.snapshot(rid)
        clock.advance(worker.lease_seconds + 1)
        restored = Runtime(root, clock=clock)
        result = restored.step(rid)
        final = restored.snapshot(rid)
        return {
            "scope": "temporary synthetic board; controlled interruption, virtual lease time",
            "after_interrupt": {"phase": pending["phase"], "publications": len(pending["publications"]),
                                "checkpoint_receipt": pending["outbox"]["receipt"]},
            "after_resume": {"phase": final["phase"], "publications": len(final["publications"]),
                             "attempts": final["outbox"]["attempts"], "receipt_reused": result["reused"]},
            "journal": [event["event"] for event in final["events"]],
        }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m latchloop")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Walk through an interrupted delivery using temporary storage.")
    sub.add_parser("wire-demo", help="Drop an actual HTTP reply on a second local process.")
    bench = sub.add_parser("compare", help="Compare the normal board with an append-only control.")
    bench.add_argument("--runs", type=int, default=20)
    bench.add_argument("--every", type=int, default=4, help="Interrupt every Nth run.")
    serve = sub.add_parser("serve", help="Start the loopback-only browser workbench and JSON API.")
    serve.add_argument("--port", type=int, default=8789)
    worker = sub.add_parser("worker", help="Deliver approved, due local runs; once unless --watch.")
    worker.add_argument("--watch", action="store_true", help="Poll until interrupted.")
    worker.add_argument("--limit", type=int, default=25, help="Maximum due runs per pass (1–100).")
    inspect = sub.add_parser("inspect", help="Replay and print an existing local run.")
    inspect.add_argument("run_id")
    for target in (inspect, serve, worker):
        target.add_argument("--data", type=Path, default=Path(".latchloop"))
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            if not 0 <= args.port <= 65535:
                parser.error("Port must be between 0 and 65535.")
            with LabServer(Runtime(args.data), args.port) as server:
                print(f"Latchloop • http://127.0.0.1:{server.server_port}/", flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            return
        if args.command == "worker":
            runtime = Runtime(args.data)
            try:
                while True:
                    outcome = runtime.drain(args.limit)
                    if outcome["examined"] or not args.watch:
                        print(json.dumps(outcome), flush=True)
                    if not args.watch:
                        return
                    time.sleep(1)
            except KeyboardInterrupt:
                return
        if args.command == "demo":
            value = walkthrough()
        elif args.command == "wire-demo":
            from .wire import wire_demo
            value = wire_demo()
        elif args.command == "compare":
            value = compare(args.runs, args.every)
        else:
            if not (args.data / "runs.sqlite3").is_file() or not (args.data / "board.sqlite3").is_file():
                parser.error("Choose a directory that already contains both databases.")
            value = Runtime(args.data).snapshot(args.run_id)
        print(json.dumps(value, ensure_ascii=False, indent=2))
    except (Conflict, Invalid, NotFound) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
