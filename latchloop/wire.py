"""Real loopback HTTP, synthetic data: model a remote commit followed by a dropped reply."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from http.client import HTTPConnection, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import multiprocessing
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .board import Delivery, LocalBoard
from .runtime import Runtime
from .simulation import DemoClock
from .workflow import Conflict, canonical, draft, effect_key, fingerprint


class _Endpoint(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, data):
        packed = canonical(data).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(packed)))
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(packed)

    def do_GET(self):
        if self.path != "/board":
            self.send_error(404)
            return
        self._send(self.server.board.read(self.server.run_id))

    def do_POST(self):
        if self.path != "/board" or self.headers.get_content_type() != "application/json":
            self.send_error(400)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError()
            message = json.loads(self.rfile.read(size))
            expected = draft("atlas", 1)
            key = effect_key(self.server.run_id, 1, fingerprint(expected))
            # This isolated fixture accepts just one synthetic payload and one logical key.
            if message != {"key": key, "body": expected, "run_id": self.server.run_id}:
                raise ValueError()
        except ValueError:
            self.send_error(400)
            return
        delivered = self.server.board.publish(**message)
        if self.server.drop_first:
            self.server.drop_first = False
            # The transaction committed. Closing before sending an HTTP status line
            # is different from returning a successful result and ignoring it.
            self.close_connection = True
            return
        self._send(asdict(delivered))


def _board_process(path, run_id, ready, stop):
    with HTTPServer(("127.0.0.1", 0), _Endpoint) as server:
        server.board = LocalBoard(path)
        server.run_id = run_id
        server.drop_first = True
        server.timeout = 0.1
        ready.send(server.server_port)
        ready.close()
        while not stop.is_set():
            server.handle_request()


class _WireBoard:
    def __init__(self, port, run_id):
        self.port, self.run_id = port, run_id

    def _request(self, method, payload=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            body = canonical(payload).encode("utf-8") if payload is not None else None
            conn.request(method, "/board", body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise Conflict("The loopback test board rejected this request.")
            return json.loads(response.read())
        finally:
            conn.close()

    def publish(self, run_id, key, body):
        return Delivery(**self._request("POST", {"run_id": run_id, "key": key, "body": body}))

    def read(self, run_id):
        if run_id != self.run_id:
            raise Conflict("This test board serves one run.")
        return self._request("GET")


@contextmanager
def _serve(path, run_id):
    if not re.fullmatch("[0-9a-f]{32}", run_id):
        raise ValueError("Expected a synthetic run ID.")
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    stop = ctx.Event()
    proc = ctx.Process(target=_board_process, args=(path, run_id, writer, stop))
    proc.start()
    writer.close()
    try:
        if not reader.poll(10):
            raise RuntimeError("The loopback board did not start.")
        yield _WireBoard(reader.recv(), run_id)
    finally:
        reader.close()
        stop.set()
        proc.join(3)
        if proc.is_alive():
            proc.terminate()
            proc.join(3)


def wire_demo():
    with TemporaryDirectory(prefix="latchloop-wire-") as folder:
        root, clock = Path(folder), DemoClock()
        runtime = Runtime(root, clock=clock)
        run = runtime.start("atlas", "wire:start")
        rid = run["id"]
        runtime.decide(rid, "approve", run["revision"], run["digest"], "wire:approve")
        with _serve(root / "board.sqlite3", rid) as board:
            client = Runtime(root, clock=clock, board=board)
            try:
                client.step(rid)
            except (RemoteDisconnected, ConnectionResetError) as error:
                dropped = type(error).__name__
            else:
                raise RuntimeError("Expected the server to drop the first reply.")
            gap = client.snapshot(rid)
            clock.advance(client.lease_seconds + 1)
            restored = Runtime(root, clock=clock, board=board)
            result = restored.step(rid)
            final = restored.snapshot(rid)
            return {"transport": "127.0.0.1 HTTP; separate process; simulated lease time",
                    "first_reply": dropped, "before_retry": gap["phase"],
                    "posts_before_retry": len(gap["publications"]),
                    "receipt_before_retry": gap["outbox"]["receipt"],
                    "after_retry": final["phase"], "attempts": final["outbox"]["attempts"],
                    "posts_after_retry": len(final["publications"]), "reused": result["reused"],
                    "receipt_matches_original": result["receipt"] == gap["publications"][0]["receipt"]}
